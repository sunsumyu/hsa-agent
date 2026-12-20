"""Unit tests for session root_model sticky affinity in ModelPoolRouter."""

from __future__ import annotations

import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from app.core.schemas import EndpointConfig, PoolConfig
from app.infra.endpoint_pool_manager import EndpointPoolManager, EndpointState
from app.infra.model_pool_router import ModelPoolRouter
from app.infra.usage_tracker import UsageTracker


class _FakeLLMFactory:
    def create_llm(self, ep_id: str, ep):
        return SimpleNamespace(id=ep_id, model_name=ep.model_name)


def _build_router(tmp_path: Path) -> tuple[ModelPoolRouter, EndpointPoolManager, UsageTracker]:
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
    router = ModelPoolRouter(pool_manager=mgr, usage_tracker=tracker, llm_factory=_FakeLLMFactory())
    return router, mgr, tracker


@pytest.mark.asyncio
async def test_sticky_affinity_keeps_healthy_root_model_on_followup(tmp_path: Path):
    router, _, tracker = _build_router(tmp_path)
    _, chosen_id = await router.get_llm_by_role(
        "planner_heavy",
        config={"configurable": {"root_model": "ppio-lightweight", "complexity": "MEDIUM"}},
    )
    assert chosen_id == "ppio-lightweight"
    obs = tracker.get_routing_observability_snapshot()
    assert obs["rule_hits"]["sticky.root_model_kept"] == 1
    assert obs["total_fallbacks"] == 0


@pytest.mark.asyncio
async def test_sticky_affinity_switches_on_high_complexity_when_history_short(tmp_path: Path):
    router, _, tracker = _build_router(tmp_path)
    _, chosen_id = await router.get_llm_by_role(
        "planner_heavy",
        config={
            "configurable": {
                "root_model": "ppio-lightweight",
                "complexity": "HIGH",
                "history_tokens": 500,
            }
        },
    )
    assert chosen_id == "ppio-premium"
    obs = tracker.get_routing_observability_snapshot()
    assert obs["fallbacks_by_reason"]["root_model_switched"] == 1


@pytest.mark.asyncio
async def test_sticky_affinity_keeps_root_model_when_history_long(tmp_path: Path):
    router, _, tracker = _build_router(tmp_path)
    _, chosen_id = await router.get_llm_by_role(
        "planner_heavy",
        config={
            "configurable": {
                "root_model": "ppio-lightweight",
                "complexity": "HIGH",
                "history_tokens": 12000,
            }
        },
    )
    assert chosen_id == "ppio-lightweight"
    assert tracker.get_routing_observability_snapshot()["rule_hits"]["sticky.root_model_kept"] == 1


@pytest.mark.asyncio
async def test_sticky_affinity_switches_when_root_model_cooling(tmp_path: Path):
    router, mgr, tracker = _build_router(tmp_path)
    mgr.states["ppio-lightweight"].is_cooling = True
    mgr.states["ppio-lightweight"].cooldown_until = time.time() + 120
    _, chosen_id = await router.get_llm_by_role(
        "planner_heavy",
        config={"configurable": {"root_model": "ppio-lightweight", "complexity": "HIGH"}},
    )
    assert chosen_id == "ppio-premium"
    assert tracker.get_routing_observability_snapshot()["fallbacks_by_reason"]["root_model_switched"] == 1


def test_llm_provider_tracks_core_role_root_model_only():
    from app.core.llm_provider import LLMProvider

    provider = LLMProvider.__new__(LLMProvider)
    provider._remember_root_model("coder", "s1", "ppio-lightweight")
    provider._remember_root_model("critic", "s1", "ppio-mimo")
    provider._remember_root_model("judge", "s1", "ppio-mimo")

    msg = SimpleNamespace(content="查一下总数")
    rc = provider._build_routing_config(None, "s1", [msg])
    assert rc["configurable"]["root_model"] == "ppio-lightweight"
    assert rc["configurable"]["complexity"] == "LOW"
    assert rc["configurable"]["history_tokens"] == int(len(msg.content) * 0.6)
