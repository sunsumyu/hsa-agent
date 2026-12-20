# -*- coding: utf-8 -*-
"""高价模型禁用校验与 429 并发限流短退避护栏单元测试。"""

import json
import time
from pathlib import Path
from unittest.mock import MagicMock, patch

import yaml

from app.core.schemas import EndpointConfig, ModelConfig, PoolConfig
from app.infra.endpoint_pool_manager import EndpointPoolManager, EndpointState
from app.infra.model_health_governor import ModelHealthGovernor
from app.infra.model_pool_router import ModelPoolRouter

DISABLED_HIGH_COST_IDS = {
    "qwen3.8-max",
    "glm-5.3",
    "kimi-k3",
    "claude-3-5-sonnet",
    "doubao-1-5-pro",
}
ENABLED_PRIMARY_IDS = {
    "ppio-premium",
    "ppio-lightweight",
    "ppio-mimo",
}


def test_endpoint_pools_config_disables_all_high_cost_chat_models():
    """验证真实配置中所有对话池已彻底禁用高价模型，主力低价端点保持启用。"""
    raw = yaml.safe_load(Path("configs/routing_policy.yaml").read_text(encoding="utf-8-sig"))
    pools = raw["pools"]

    seen_primary = set()
    for pool_id, pool_cfg in pools.items():
        if pool_id in {"vision", "reranker"}:
            continue
        for ep in pool_cfg.get("endpoints", []):
            ep_id = ep["id"]
            if ep_id in DISABLED_HIGH_COST_IDS:
                assert ep.get("weight", -1) == 0, f"{pool_id}.{ep_id} weight 必须为 0"
                assert ep.get("daily_quota", -1) == 0, f"{pool_id}.{ep_id} daily_quota 必须为 0"
            if pool_id == "tier-1-chat" and ep_id in ENABLED_PRIMARY_IDS:
                assert ep.get("weight", 0) > 0
                assert ep.get("daily_quota", 0) > 0
                seen_primary.add(ep_id)

    assert seen_primary == ENABLED_PRIMARY_IDS


def test_pool_manager_and_router_never_select_or_fallback_disabled_endpoints(monkeypatch):
    """验证权重或配额为 0 的高价端点既不会被选中，也不会进入 with_fallbacks 降级链。"""
    monkeypatch.setenv("LLM_API_KEY", "dummy-test-key")

    ep_disabled_weight = EndpointConfig(
        id="qwen3.8-max",
        family="qwen",
        platform="anthropic",
        provider="anthropic",
        model_name="qwen3.8-max",
        api_key_env="LLM_API_KEY",
        weight=0,
        daily_quota=10000000,
    )
    ep_disabled_quota = EndpointConfig(
        id="glm-5.3",
        family="glm",
        platform="anthropic",
        provider="anthropic",
        model_name="glm-5.3",
        api_key_env="LLM_API_KEY",
        weight=180,
        daily_quota=0,
    )
    ep_primary = EndpointConfig(
        id="ppio-premium",
        family="glm",
        platform="anthropic",
        provider="anthropic",
        model_name="zai-org/glm-5.3-flash",
        api_key_env="LLM_API_KEY",
        weight=300,
        daily_quota=10000000,
    )

    mgr = EndpointPoolManager.__new__(EndpointPoolManager)
    mgr.pools = {
        "tier-1-chat": PoolConfig(
            display_name="test",
            tools_support=True,
            fallback_pool=None,
            endpoints=[ep_disabled_weight, ep_disabled_quota, ep_primary],
        )
    }
    mgr.roles = {}
    mgr.states = {
        ep.id: EndpointState(ep) for ep in (ep_disabled_weight, ep_disabled_quota, ep_primary)
    }
    # 模拟即使主力端点历史健康分曾为 0，只要未冷却且配额安全仍可恢复选路
    mgr.states["ppio-premium"].stability = 0.0

    with patch("app.infra.endpoint_pool_manager.usage_tracker") as mock_ut:
        mock_ut.check_limit.return_value = (True, 0, 10000000, "OK")
        mock_ut.get_stability_score.return_value = 0.0

        selected = mgr.select_best_endpoint("tier-1-chat")
        assert selected is not None
        assert selected.id == "ppio-premium"

        # 所有有效端点都被移出后，绝不退回禁用高价端点
        mgr.states["ppio-premium"].is_cooling = True
        mgr.states["ppio-premium"].cooldown_until = time.time() + 60
        assert mgr.select_best_endpoint("tier-1-chat") is None

        # ModelPoolRouter 的 fallback 链也不得包含禁用高价端点
        mgr.states["ppio-premium"].is_cooling = False
        mock_factory = MagicMock()
        main_llm_mock = MagicMock()
        mock_factory.create_llm.return_value = main_llm_mock
        router = ModelPoolRouter(pool_manager=mgr, usage_tracker=mock_ut, llm_factory=mock_factory)

        llm, selected_id = router.get_llm_from_pool("tier-1-chat")
        assert selected_id == "ppio-premium"
        assert llm is main_llm_mock
        assert mock_factory.create_llm.call_count == 1
        main_llm_mock.with_fallbacks.assert_not_called()


def test_429_rate_limit_uses_short_backoff_and_preserves_stability_floor():
    """验证 429 并发限流仅短退避约 15 秒，且多次 429 不会将健康分扣成 0。"""
    ep = EndpointConfig(
        id="ppio-premium",
        family="glm",
        platform="anthropic",
        provider="anthropic",
        model_name="zai-org/glm-5.3-flash",
        api_key_env="PPIO_LLM_API_KEY",
        weight=300,
        daily_quota=10000000,
    )
    mgr = EndpointPoolManager.__new__(EndpointPoolManager)
    mgr.pools = {}
    mgr.roles = {}
    mgr.states = {"ppio-premium": EndpointState(ep)}

    before = time.time()
    with patch("app.infra.endpoint_pool_manager.usage_tracker"):
        mgr.record_failure("ppio-premium", "HTTP 429 Too Many Requests: rate limit exceeded")

    cooldown_left = mgr.states["ppio-premium"].cooldown_until - before
    assert 10.0 <= cooldown_left <= 20.0

    # 真实余额/配额耗尽依然走长效 7200s 熔断
    before_quota = time.time()
    with patch("app.infra.endpoint_pool_manager.usage_tracker"):
        mgr.record_failure("ppio-premium", "HTTP 403 insufficient_quota balance exhausted")
    assert mgr.states["ppio-premium"].cooldown_until - before_quota >= 7000.0

    # ModelHealthGovernor 连续 10 次 429 扣分仍保底 >= 0.2
    scores = {}
    gov = ModelHealthGovernor(
        model_configs={
            "ppio-premium": ModelConfig(
                provider="anthropic",
                model_name="zai-org/glm-5.3-flash",
                api_key_env="PPIO_LLM_API_KEY",
            )
        },
        blacklist_expiry={},
        stability_scores=scores,
    )
    for _ in range(10):
        gov.record_failure("ppio-premium", "429 Too Many Requests: concurrency limit")
    assert scores["ppio-premium"] >= 0.2
