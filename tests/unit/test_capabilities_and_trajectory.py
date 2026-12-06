"""
tests/unit/test_capabilities_and_trajectory.py
==============================================
End-to-end unit tests for:
1. Hot-pluggable CapabilityRegistry (mount / unmount / modify)
2. Isolated per-capability testing
3. Mounted vs Unmounted A/B diff comparison (accuracy pp, latency, cost)
4. Full-lifecycle QualityTrajectoryStore attribution across capability changes
5. FastAPI /api/capabilities & /api/trajectory endpoints + Egress ops-plane guard
"""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from app.core.evaluation.capability_eval import (
    run_capability_ab_comparison,
    run_isolated_capability_test,
)
from app.core.evaluation.trajectory import QualityTrajectoryStore
from cores.capabilities.builtin_funnel import register_builtin_capabilities
from cores.capabilities.registry import CapabilityRegistry


@pytest.fixture(autouse=True)
def _clean_capabilities():
    CapabilityRegistry.reset()
    register_builtin_capabilities()
    yield
    CapabilityRegistry.reset()
    register_builtin_capabilities()


@pytest.mark.asyncio
async def test_isolated_capability_evaluation_records_trajectory(tmp_path):
    store = QualityTrajectoryStore(db_path=str(tmp_path / "traj.db"))
    cases = [
        {"case_id": "c1", "question": "查看历史会话", "expected_intent": "SESSION_LIST"},
        {"case_id": "c2", "question": "帮助", "expected_intent": "HELP"},
        {"case_id": "c3", "question": "随机长尾问题", "expected_intent": "GENERAL_REASONING"},
    ]
    res = await run_isolated_capability_test("rule_fast_track", cases, trajectory_store=store)
    assert res["metrics"]["total_cases"] == 3
    assert res["metrics"]["passed_cases"] == 2
    assert res["metrics"]["cost_usd"] == 0.0
    assert res["trajectory_point"]["suite_name"] == "isolated:rule_fast_track"

    points = store.list_quality_points(suite_name="isolated:rule_fast_track")
    assert len(points) == 1
    assert points[0]["capability_snapshot"]["enabled_ids"] == ["rule_fast_track"]


@pytest.mark.asyncio
async def test_mount_vs_unmount_ab_comparison_quantifies_deltas(tmp_path):
    store = QualityTrajectoryStore(db_path=str(tmp_path / "ab.db"))
    cases = [
        {"case_id": "q1", "question": "查看历史会话", "expected_intent": "SESSION_LIST"},
        {"case_id": "q2", "question": "检查算力状态", "expected_intent": "ENDPOINT_HEALTH"},
        {"case_id": "q3", "question": "分析一下内存情况", "expected_intent": "DATA_ANALYSIS"},
    ]

    assert CapabilityRegistry.is_mounted("rule_fast_track") is True
    ab = await run_capability_ab_comparison(
        "rule_fast_track",
        cases,
        suite_name="funnel:l1_ab",
        trajectory_store=store,
    )
    # Original mount state must be restored
    assert CapabilityRegistry.is_mounted("rule_fast_track") is True

    # Without L1, q1 & q2 fall through to L3 LLM (GENERAL_REASONING != SESSION_LIST/ENDPOINT_HEALTH)
    assert ab["unmounted_metrics"]["passed_cases"] == 1
    # With L1 mounted, q1 & q2 match deterministically at zero cost
    assert ab["mounted_metrics"]["passed_cases"] == 3
    assert ab["deltas"]["task_completion_delta_pp"] == pytest.approx(66.67, abs=0.1)
    assert ab["deltas"]["cost_delta_pct"] < 0
    assert ab["deltas"]["e2e_avg_delta_ms"] < 0
    assert set(ab["improved_cases"]) == {"q1", "q2"}
    assert ab["regressed_cases"] == []
    assert "+MOUNT rule_fast_track@1.0.0" in ab["attribution_summary"]


def test_full_lifecycle_trajectory_attributes_mount_unmount_and_modify(tmp_path):
    store = QualityTrajectoryStore(db_path=str(tmp_path / "lifecycle.db"))
    CapabilityRegistry.add_change_listener(store.record_capability_event)

    # 1. Baseline: all 3 mounted
    p1 = store.record_quality_point(
        source="eval_run",
        suite_name="core_intent",
        run_id="run-1",
        metrics={"task_completion_rate": 0.90, "cost_usd": 0.10, "e2e_avg_ms": 400.0},
    )
    assert p1["deltas_vs_prev"] == {}

    # 2. Unmount L2 small model -> accuracy drops, cost rises
    CapabilityRegistry.unmount("small_model_classifier", reason="ablation test")
    p2 = store.record_quality_point(
        source="eval_run",
        suite_name="core_intent",
        run_id="run-2",
        metrics={"task_completion_rate": 0.82, "cost_usd": 0.18, "e2e_avg_ms": 650.0},
    )
    assert "-UNMOUNT small_model_classifier@1.0.0" in p2["attributed_changes"]
    assert p2["deltas_vs_prev"]["task_completion_delta_pp"] == -8.0
    assert p2["deltas_vs_prev"]["cost_delta_pct"] == 80.0

    # 3. Re-mount L2 with v2.0.0 -> accuracy improves +13pp
    CapabilityRegistry.mount("small_model_classifier", reason="upgrade v2")
    CapabilityRegistry.modify("small_model_classifier", version="2.0.0", config_hash="l2-slm-v2", reason="fine-tuned")
    p3 = store.record_quality_point(
        source="eval_run",
        suite_name="core_intent",
        run_id="run-3",
        metrics={"task_completion_rate": 0.95, "cost_usd": 0.05, "e2e_avg_ms": 180.0},
    )
    assert "+MOUNT small_model_classifier@2.0.0" in p3["attributed_changes"]
    assert p3["deltas_vs_prev"]["task_completion_delta_pp"] == 13.0
    assert p3["deltas_vs_prev"]["cost_delta_pct"] == pytest.approx(-72.22, abs=0.1)

    timeline = store.get_trajectory_timeline(suite_name="core_intent")
    assert timeline["total_points"] == 3
    assert timeline["total_events"] >= 3


def test_capabilities_api_endpoints_and_admin_guard(monkeypatch):
    from app.main import app

    monkeypatch.setenv("ARGUS_ADMIN_TOKEN", "secret-admin")
    client = TestClient(app)

    # Non-admin must be rejected on ops plane
    resp_denied = client.get("/api/capabilities")
    assert resp_denied.status_code == 403

    headers = {"X-Argus-Admin-Token": "secret-admin"}
    resp_list = client.get("/api/capabilities", headers=headers)
    assert resp_list.status_code == 200
    body = resp_list.json()
    assert len(body["capabilities"]) >= 3

    resp_ab = client.post(
        "/api/capabilities/rule_fast_track/ab-compare",
        headers=headers,
        json={
            "suite_name": "api:ab_test",
            "cases": [{"case_id": "t1", "question": "查看历史会话", "expected_intent": "SESSION_LIST"}],
        },
    )
    assert resp_ab.status_code == 200
    assert resp_ab.json()["deltas"]["task_completion_delta_pp"] == 100.0

    resp_tl = client.get("/api/trajectory/timeline?suite_name=api:ab_test", headers=headers)
    assert resp_tl.status_code == 200
    assert resp_tl.json()["total_points"] >= 2


def test_runtime_telemetry_captures_active_capabilities_and_checkpoints(monkeypatch):
    from app.core.evaluation.telemetry import record_stream_runtime_sample, runtime_telemetry_ring
    from app.main import app

    CapabilityRegistry.unmount("llm_fallback", reason="runtime test")
    record_stream_runtime_sample(
        session_id="rt-cap-1",
        model_id="generic",
        ttft_ms=12.5,
        e2e_latency_ms=45.0,
        tool_calls_total=1,
        tool_success_count=1,
        total_tokens=100,
    )
    latest = runtime_telemetry_ring.get_snapshot()["recent_samples"][0]
    assert "rule_fast_track" in latest["active_capabilities"]
    assert "llm_fallback" not in latest["active_capabilities"]

    monkeypatch.setenv("ARGUS_ADMIN_TOKEN", "secret-admin")
    client = TestClient(app)
    resp = client.post(
        "/api/trajectory/runtime-checkpoint?suite_name=runtime:test",
        headers={"X-Argus-Admin-Token": "secret-admin"},
    )
    assert resp.status_code == 200
    pt = resp.json()["trajectory_point"]
    assert pt["source"] == "runtime"
    assert "llm_fallback" not in pt["capability_snapshot"]["enabled_ids"]


@pytest.mark.asyncio
async def test_config_driven_rule_reload_tracks_hash_and_trajectory(tmp_path):
    store = QualityTrajectoryStore(db_path=str(tmp_path / "cfg_traj.db"))
    CapabilityRegistry.add_change_listener(store.record_capability_event)

    plugin = CapabilityRegistry.get("rule_fast_track")
    cases = [{"case_id": "c_new", "question": "导出报告", "expected_intent": "EXPORT_REPORT"}]

    # Before config update: rule_fast_track does not match "导出报告"
    before = await run_isolated_capability_test("rule_fast_track", cases, trajectory_store=store)
    assert before["metrics"]["passed_cases"] == 0

    # Update YAML rules externally and reload -> auto-computes new SHA-256 config_hash & emits MODIFY
    custom_yaml = tmp_path / "funnel_v2.yaml"
    custom_yaml.write_text(
        'rule_fast_track:\n  version: "1.1.0"\n  rules:\n    - intent: EXPORT_REPORT\n      pattern: "^导出报告$"\n',
        encoding="utf-8",
    )
    new_hash = plugin.reload_from_config(custom_yaml)
    assert new_hash != "unloaded"

    after = await run_isolated_capability_test("rule_fast_track", cases, trajectory_store=store)
    assert after["metrics"]["passed_cases"] == 1
    assert after["trajectory_point"]["deltas_vs_prev"]["task_completion_delta_pp"] == 100.0
    assert any("~MODIFY rule_fast_track" in c for c in after["trajectory_point"]["attributed_changes"])


@pytest.mark.asyncio
async def test_funnel_pipeline_respects_dynamic_priority_ocp():
    from cores.capabilities.builtin_funnel import FunnelPipelineRunner
    from cores.capabilities.registry import CapabilityMetadata, CapabilityPlugin

    class L0SemanticCacheCapability(CapabilityPlugin):
        metadata = CapabilityMetadata(
            capability_id="l0_semantic_cache",
            name="L0 语义缓存",
            layer="L0_CACHE",
            version="1.0.0",
            priority=5,  # Higher precedence than L1 (10)
            tags=("funnel",),
        )

        async def execute(self, payload):
            return {"handled": True, "intent": "CACHED_HIT", "layer": "L0_CACHE", "latency_ms": 0.2, "total_tokens": 0, "cost_usd": 0.0}

    CapabilityRegistry.register(L0SemanticCacheCapability(), mount=True, reason="ocp test")
    res = await FunnelPipelineRunner.route({"question": "查看历史会话"})
    assert res["handled_by"] == "l0_semantic_cache"
    assert res["intent"] == "CACHED_HIT"
