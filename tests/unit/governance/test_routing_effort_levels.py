"""Unit tests for standard / high / max effort_level presets in routing policy."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest
import yaml

from app.core.schemas import EndpointConfig, PoolConfig
from app.infra.endpoint_pool_manager import EndpointPoolManager, EndpointState
from app.infra.model_pool_router import ModelPoolRouter
from app.infra.routing_policy import RoutingPolicyEngine, RoutingPolicyValidationError, get_routing_policy
from app.infra.usage_tracker import UsageTracker


class _FakeLLMFactory:
    def create_llm(self, ep_id: str, ep):
        return SimpleNamespace(id=ep_id, model_name=ep.model_name)


def _build_router(tmp_path: Path) -> ModelPoolRouter:
    tracker = UsageTracker(
        stats_path=str(tmp_path / "usage_stats.json"),
        config_path="configs/routing_policy.yaml",
    )
    ep_light = EndpointConfig(
        id="ppio-lightweight",
        family="deepseek",
        provider="anthropic",
        model_name="deepseek/deepseek-v4.1-flash",
        api_key_env="DUMMY",
        weight=280,
        daily_quota=1000000,
    )
    ep_premium = EndpointConfig(
        id="ppio-premium",
        family="glm",
        provider="anthropic",
        model_name="zai-org/glm-5.3-flash",
        api_key_env="DUMMY",
        weight=300,
        daily_quota=1000000,
    )
    mgr = EndpointPoolManager.__new__(EndpointPoolManager)
    mgr.pools = {
        "tier-1-chat": PoolConfig(display_name="Tier 1", tools_support=True, endpoints=[ep_light, ep_premium])
    }
    mgr.roles = {}
    mgr.states = {ep_light.id: EndpointState(ep_light), ep_premium.id: EndpointState(ep_premium)}
    return ModelPoolRouter(pool_manager=mgr, usage_tracker=tracker, llm_factory=_FakeLLMFactory())


def test_real_policy_has_three_effort_levels():
    policy = get_routing_policy()
    assert set(policy.effort_levels.keys()) == {"standard", "high", "max"}
    assert policy.default_effort_level == "high"

    std_rule = policy.resolve_rule("planner_heavy", "HIGH", effort_level="standard")
    max_rule = policy.resolve_rule("planner_heavy", "HIGH", effort_level="max")
    assert std_rule is not None and max_rule is not None
    assert std_rule.cost_weight > max_rule.cost_weight
    assert max_rule.capability_weight > std_rule.capability_weight


def test_invalid_default_effort_level_rejected_fail_closed(tmp_path: Path):
    doc = {
        "version": "1.0",
        "default_effort_level": "ultra",
        "effort_levels": {
            "standard": {"health_weight": 0.4, "capability_weight": 0.1, "cost_weight": 0.5}
        },
        "pools": {},
        "roles": {},
        "routing_rules": [],
    }
    bad_file = tmp_path / "bad_effort.yaml"
    bad_file.write_text(yaml.safe_dump(doc), encoding="utf-8")
    with pytest.raises(RoutingPolicyValidationError, match="default_effort_level"):
        RoutingPolicyEngine(bad_file)


@pytest.mark.asyncio
async def test_effort_level_controls_root_model_upgrade(tmp_path: Path):
    router = _build_router(tmp_path)

    # standard keeps lightweight root model even on short-history HIGH task
    _, chosen_std = await router.get_llm_by_role(
        "planner_heavy",
        config={
            "configurable": {
                "root_model": "ppio-lightweight",
                "complexity": "HIGH",
                "history_tokens": 500,
                "effort_level": "standard",
            }
        },
    )
    assert chosen_std == "ppio-lightweight"

    # max upgrades even when history is 12000 tokens (< 24000 threshold)
    _, chosen_max = await router.get_llm_by_role(
        "planner_heavy",
        config={
            "configurable": {
                "root_model": "ppio-lightweight",
                "complexity": "HIGH",
                "history_tokens": 12000,
                "effort_level": "max",
            }
        },
    )
    assert chosen_max == "ppio-premium"
