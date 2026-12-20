"""Unit tests for health-aware/RBAC/cost ranker, observability, and eval gates."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

from app.core.evaluation.models import CaseEvalMetrics, EvalGateThresholds
from app.core.evaluation.scorers import aggregate_metrics, evaluate_gates
from app.core.evaluation.telemetry import eval_telemetry_scope
from app.core.schemas import EndpointConfig, PoolConfig
from app.infra.endpoint_pool_manager import EndpointPoolManager, EndpointState
from app.infra.routing_policy import RoutingRule
from app.infra.usage_tracker import UsageTracker


def _build_test_pool_manager(tmp_path: Path, monkeypatch) -> tuple[EndpointPoolManager, UsageTracker]:
    stats_file = tmp_path / "usage_stats.json"
    tracker = UsageTracker(stats_path=str(stats_file), config_path="configs/routing_policy.yaml")
    monkeypatch.setattr("app.infra.endpoint_pool_manager.usage_tracker", tracker)
    monkeypatch.setenv("TEST_KEY", "sk-test")

    mgr = EndpointPoolManager.__new__(EndpointPoolManager)
    ep_fast = EndpointConfig(
        id="ep-fast",
        family="fast",
        provider="anthropic",
        model_name="m-fast",
        api_key_env="TEST_KEY",
        weight=100,
        daily_quota=1000000,
        input_cost_1k=0.0001,
        output_cost_1k=0.0002,
    )
    ep_rich = EndpointConfig(
        id="ep-rich",
        family="rich",
        provider="anthropic",
        model_name="m-rich",
        api_key_env="TEST_KEY",
        weight=100,
        daily_quota=1000000,
        input_cost_1k=0.001,
        output_cost_1k=0.002,
    )
    mgr.pools = {
        "p-test": PoolConfig(display_name="Test Pool", tools_support=True, endpoints=[ep_fast, ep_rich])
    }
    mgr.roles = {}
    mgr.states = {ep_fast.id: EndpointState(ep_fast), ep_rich.id: EndpointState(ep_rich)}
    return mgr, tracker


def test_rank_candidates_respects_rbac_and_records_skip_reasons(tmp_path: Path, monkeypatch):
    mgr, tracker = _build_test_pool_manager(tmp_path, monkeypatch)
    fake_policy = SimpleNamespace(
        roles={"junior": SimpleNamespace(allowed_models=frozenset({"ep-fast"}))}
    )
    monkeypatch.setattr("app.core.governance.policy_engine.get_governance_policy", lambda: fake_policy)

    rule = RoutingRule(
        rule_id="test.rbac.rule",
        role="coder",
        complexity="LOW",
        pool="p-test",
        health_weight=0.5,
        capability_weight=0.2,
        cost_weight=0.3,
    )
    ranked = mgr.rank_candidates("p-test", principal_role="junior", rule=rule, record_skips=True)
    assert [ep.id for ep, _ in ranked] == ["ep-fast"]

    obs = tracker.get_governance_snapshot()["routing_observability"]
    assert obs["skips_by_reason"]["rbac_denied"] == 1
    assert obs["skips_by_model"]["ep-rich"] == 1
    assert obs["total_skips"] == 1


def test_rank_candidates_prefers_cheaper_model_when_cost_weight_high(tmp_path: Path, monkeypatch):
    mgr, _ = _build_test_pool_manager(tmp_path, monkeypatch)
    rule = RoutingRule(
        rule_id="test.cost.rule",
        role="io_router",
        complexity="LOW",
        pool="p-test",
        health_weight=0.2,
        capability_weight=0.0,
        cost_weight=0.8,
    )
    ranked = mgr.rank_candidates("p-test", rule=rule, record_skips=False)
    assert [ep.id for ep, _ in ranked] == ["ep-fast", "ep-rich"]


def test_routing_observability_syncs_with_eval_scope_and_gate(tmp_path: Path, monkeypatch):
    stats_file = tmp_path / "usage_stats.json"
    tracker = UsageTracker(stats_path=str(stats_file), config_path="configs/routing_policy.yaml")

    with eval_telemetry_scope() as scope:
        tracker.record_rule_hit("role.planner_heavy.high")
        tracker.record_routing_skip("ppio-mimo", "cooling", rule_id="role.planner_heavy.high")
        tracker.record_routing_fallback("tier-1-chat", "tier-2-chat", "pool_exhausted", rule_id="role.planner_heavy.high")

    assert scope.routing_skip_count == 1
    assert scope.routing_fallback_count == 1
    assert scope.routing_skips_by_reason["cooling"] == 1
    assert scope.routing_fallbacks_by_reason["pool_exhausted"] == 1
    assert scope.routing_rule_hits["role.planner_heavy.high"] == 1

    obs = tracker.get_routing_observability_snapshot()
    assert obs["rule_hits"]["role.planner_heavy.high"] == 1
    assert obs["total_skips"] == 1
    assert obs["total_fallbacks"] == 1

    cases = [
        CaseEvalMetrics(
            case_id="c1",
            passed=True,
            cost_usd=0.02,
            routing_skip_count=1,
            routing_fallback_count=2,
            routing_rule_hits={"role.planner_heavy.high": 2},
        ),
        CaseEvalMetrics(
            case_id="c2",
            passed=False,
            cost_usd=0.04,
            routing_skip_count=0,
            routing_fallback_count=1,
            routing_rule_hits={"role.planner_heavy.high": 1, "role.io_router.any": 1},
        ),
    ]
    summary = aggregate_metrics(cases)
    assert summary.total_routing_skips == 1
    assert summary.total_routing_fallbacks == 3
    assert summary.avg_routing_fallbacks_per_case == 1.5
    assert summary.metrics_by_rule_id["role.planner_heavy.high"] == {
        "cases": 2.0,
        "total_hits": 3.0,
        "pass_rate": 0.5,
        "avg_cost_usd": 0.03,
        "avg_fallbacks": 1.5,
    }
    assert summary.metrics_by_rule_id["role.io_router.any"]["pass_rate"] == 0.0

    ok, failures = evaluate_gates(summary, EvalGateThresholds(max_routing_fallback_count=2))
    assert not ok
    assert any("路由回退次数" in f for f in failures)
