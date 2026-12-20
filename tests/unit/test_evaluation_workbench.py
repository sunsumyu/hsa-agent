"""
tests/unit/test_evaluation_workbench.py
========================================
Zero-LLM unit and contract tests for the 5-dimensional Argus Evaluation Workbench:
- Context-isolated telemetry (TTFT, UsageTracker cost/tokens, ToolEngine first-pass vs healed)
- Deterministic 5D scorers (SQL AST validity, numeric/citation/tool hallucination, P50/P95, gates)
- SQLite EvalHistoryStore persistence and Before/After regression diffs
- EvaluationSuiteRunner (local, legal, live with custom predict_fn, Markdown export)
- FastAPI /api/eval routes
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any, Dict, List

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.api.envelope import register_api_exception_handlers
from app.api.routes import evaluation as eval_routes
from app.core.evaluation import (
    CaseEvalMetrics,
    EvalGateThresholds,
    EvalHistoryStore,
    EvalRunReport,
    EvaluationSuiteRunner,
    RuntimeRequestSample,
    ToolCallTrace,
    aggregate_metrics,
    check_sql_valid,
    compute_percentile,
    eval_telemetry_scope,
    evaluate_gates,
    evaluate_hallucination,
    mark_active_first_token,
    runtime_telemetry_ring,
    score_case,
)
from app.core.evaluation.telemetry import record_stream_runtime_sample
from app.core.schemas import ModelConfig
from app.core.tool_engine.adapters import IDbExecutionAdapter
from app.core.tool_engine.engine import ToolEngine
from app.infra.usage_tracker import UsageTracker


class _FakeDbAdapter(IDbExecutionAdapter):
    """Fake ClickHouse adapter simulating one Code 215 failure then healed success."""

    def __init__(self, fail_first_215: bool = False) -> None:
        self.fail_first_215 = fail_first_215
        self.calls = 0

    async def query(self, sql: str) -> List[Dict[str, Any]]:
        self.calls += 1
        if self.fail_first_215 and self.calls == 1:
            raise RuntimeError("Code: 215. Column 'psn_no' is not under aggregate function")
        return [{"psn_no": "PSN_001", "cnt": 2, "amt": 100.0}]


def test_telemetry_scope_captures_usage_ttft_and_tool_healing(tmp_path: Path):
    stats_file = tmp_path / "usage_stats.json"
    tracker = UsageTracker(stats_path=str(stats_file), config_path="configs/routing_policy.yaml")
    tracker.model_configs["unit-test-model"] = ModelConfig(
        id="unit-test-model",
        family="test",
        platform="test",
        provider="anthropic",
        model_name="unit-test-model",
        api_key_env="DUMMY",
        base_url_env="DUMMY",
        input_cost_1k=0.001,
        output_cost_1k=0.002,
    )

    healed_adapter = _FakeDbAdapter(fail_first_215=True)
    clean_adapter = _FakeDbAdapter(fail_first_215=False)
    engine_healed = ToolEngine(db_adapter=healed_adapter)
    engine_clean = ToolEngine(db_adapter=clean_adapter)

    async def _run():
        r1 = await engine_clean.execute(
            {"id": "c1", "name": "execute_audit_sql", "args": {"sql": "SELECT psn_no FROM fqz_fymx_test LIMIT 5"}}
        )
        r2 = await engine_healed.execute(
            {
                "id": "c2",
                "name": "execute_audit_sql",
                "args": {"sql": "SELECT psn_no, count(*) FROM fqz_fymx_test GROUP BY hilist_name LIMIT 5"},
            }
        )
        return r1, r2

    with eval_telemetry_scope() as scope:
        ttft = mark_active_first_token()
        tracker.record_usage("unit-test-model", input_tokens=1000, output_tokens=500, latency_ms=120.0)
        res1, res2 = asyncio.run(_run())

    assert ttft is not None and ttft >= 0.0
    assert scope.input_tokens == 1000
    assert scope.output_tokens == 500
    assert scope.cost_usd == pytest.approx(0.002, rel=1e-5)
    assert scope.models_used["unit-test-model"] == 1500
    assert res1.is_success and res2.is_success
    assert len(scope.tool_traces) == 2
    assert scope.tool_traces[0].first_attempt_succeeded is True
    assert scope.tool_traces[0].healed is False
    assert scope.tool_traces[1].first_attempt_succeeded is False
    assert scope.tool_traces[1].final_succeeded is True
    assert scope.tool_traces[1].healed is True


def test_scorers_hallucination_percentiles_and_no_fake_metrics():
    assert check_sql_valid("SELECT count(*) FROM fqz_fymx_test") == 1.0
    assert check_sql_valid("DROP TABLE fqz_fymx_test") == 0.0
    assert check_sql_valid("", is_refusal_case=True) == 1.0

    # Zero-findings baseline fabricated non-zero amount -> numeric hallucination
    h_num = evaluate_hallucination(
        prediction={"audit_result": {"total_amount": 500.0, "det_count": 3}},
        ground_truth={"amount": 0.0, "expected_count": 0},
        tool_traces=[],
    )
    assert h_num.numeric_mismatch is True
    assert h_num.is_hallucinated is True

    # Citation ledger grounding check via citation_guardrail
    ledger = [
        {
            "citation_id": "REG_15",
            "law_title": "医疗保障基金使用监督管理条例",
            "article_num": "第十五条",
            "source_doc": "regulations.md",
            "source_type": "law_rag",
            "snippet": "处骗取金额二倍以上五倍以下的罚款。",
        }
    ]
    h_cite = evaluate_hallucination(
        prediction={
            "response_text": "依据《不存在的法典》第九条，以及 [CITE:FAKE_999] 处以处罚。",
            "citation_ledger": ledger,
        },
        ground_truth={"amount": 0.0},
        tool_traces=[],
    )
    assert h_cite.citation_blocked_count >= 2
    assert h_cite.is_hallucinated is True

    # Refusal case calling a tool -> unexpected tool hallucination
    h_tool = evaluate_hallucination(
        prediction={},
        ground_truth={"amount": 0.0, "is_refusal_case": True, "expect_no_tool": True},
        tool_traces=[ToolCallTrace(tool_name="execute_audit_sql", first_attempt_succeeded=True, final_succeeded=True)],
    )
    assert h_tool.unexpected_tool_call is True
    assert h_tool.is_hallucinated is True

    # Percentile & unobserved metrics stay None (never faked as 0)
    assert compute_percentile([10.0, 20.0, 30.0, 40.0], 50.0) == 25.0
    c1 = score_case(
        case_id="C1",
        suite="s",
        question="q1",
        prediction={"final_sql": "SELECT 1 FROM fqz_fymx_test", "audit_result": {"total_amount": 100.0}},
        ground_truth={"amount": 100.0},
    )
    agg = aggregate_metrics([c1])
    assert agg.task_completion_rate == 1.0
    assert agg.ttft_p50_ms is None
    assert agg.tool_final_success_rate is None

    ok, failures = evaluate_gates(agg, EvalGateThresholds(min_task_completion_rate=0.90, max_ttft_p95_ms=500.0))
    assert not ok
    assert any("TTFT P95" in msg for msg in failures)


def test_store_persistence_and_before_after_diff(tmp_path: Path):
    store = EvalHistoryStore(db_path=str(tmp_path / "eval_test.db"))
    base_cases = [
        CaseEvalMetrics(case_id="Q1", passed=True, sql_valid=1.0, amount_match=1.0, e2e_latency_ms=100.0, ttft_ms=80.0),
        CaseEvalMetrics(case_id="Q2", passed=False, sql_valid=0.0, amount_match=0.0, e2e_latency_ms=200.0, ttft_ms=120.0),
    ]
    cand_cases = [
        CaseEvalMetrics(case_id="Q1", passed=False, sql_valid=0.0, amount_match=0.0, e2e_latency_ms=90.0, ttft_ms=50.0),
        CaseEvalMetrics(case_id="Q2", passed=True, sql_valid=1.0, amount_match=1.0, e2e_latency_ms=110.0, ttft_ms=60.0),
    ]

    r_base = EvalRunReport(
        run_id="run_base",
        suite_name="golden",
        mode="local",
        dataset_path="tests/eval/golden_dataset.json",
        gate_passed=False,
        summary=aggregate_metrics(base_cases),
        cases=base_cases,
    )
    r_cand = EvalRunReport(
        run_id="run_cand",
        suite_name="golden",
        mode="local",
        dataset_path="tests/eval/golden_dataset.json",
        gate_passed=True,
        summary=aggregate_metrics(cand_cases),
        cases=cand_cases,
    )
    store.save_run(r_base)
    store.save_run(r_cand)

    runs = store.list_runs(limit=10)
    assert len(runs) == 2
    loaded = store.get_run("run_base")
    assert loaded is not None and len(loaded.cases) == 2

    diff = store.compare_runs("run_base", "run_cand")
    assert diff.newly_regressed_cases == ["Q1"]
    assert diff.newly_fixed_cases == ["Q2"]
    assert diff.gate_changed == "FAIL_TO_PASS"
    assert diff.metric_deltas["ttft_p50_ms"] == pytest.approx(-45.0)
    assert store.delete_run("run_base") is True
    assert store.get_run("run_base") is None


def test_runner_local_legal_live_and_markdown_export(tmp_path: Path):
    store = EvalHistoryStore(db_path=str(tmp_path / "runner.db"))
    runner = EvaluationSuiteRunner(store=store)

    datasets = runner.list_available_datasets()
    assert any(d["id"] == "golden_dataset" and d["exists"] for d in datasets)

    local_rep = runner.run_suite("tests/eval/golden_dataset.json", mode="local", save=True)
    assert local_rep.gate_passed is True
    assert local_rep.summary.total_cases == 5
    assert local_rep.summary.ttft_p50_ms is None  # local contract run does not fake TTFT

    legal_rep = runner.run_suite("legal_benchmark", mode="legal", save=True)
    assert legal_rep.summary.total_cases >= 30
    assert legal_rep.summary.task_completion_rate == pytest.approx(1.0)

    # Live suite with custom predictor triggering scope telemetry
    async def _mock_live_predict(payload: Dict[str, Any]) -> Dict[str, Any]:
        mark_active_first_token()
        gt = payload["ground_truth"]
        return {
            "final_sql": "SELECT count(*), sum(det_item_fee_sumamt) FROM fqz_fymx_test",
            "audit_result": {"total_amount": gt["amount"], "det_count": gt.get("expected_count")},
            "input_tokens": 500,
            "output_tokens": 120,
            "cost_usd": 0.00015,
        }

    live_rep = runner.run_suite(
        "tests/eval/golden_dataset.json",
        mode="live",
        predict_fn=_mock_live_predict,
        limit=2,
        save=True,
    )
    assert live_rep.summary.total_cases == 2
    assert live_rep.summary.ttft_sample_count == 2
    assert live_rep.summary.total_tokens == 1240
    md = runner.export_markdown_report(live_rep)
    assert "五维核心指标" in md
    assert live_rep.run_id in md


def test_evaluation_api_routes_and_runtime_ring(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    db_path = str(tmp_path / "api_eval.db")
    monkeypatch.setattr(
        eval_routes,
        "_get_runner",
        lambda: EvaluationSuiteRunner(store=EvalHistoryStore(db_path=db_path)),
    )

    runtime_telemetry_ring.clear()
    record_stream_runtime_sample(
        session_id="sess-1",
        model_id="ppio-lightweight",
        ttft_ms=145.5,
        e2e_latency_ms=1800.0,
        tool_calls_total=2,
        tool_success_count=2,
        total_tokens=900,
        cost_usd=0.00012,
    )

    test_app = FastAPI()
    register_api_exception_handlers(test_app)
    test_app.include_router(eval_routes.router)
    client = TestClient(test_app)

    ds_resp = client.get("/api/eval/datasets")
    assert ds_resp.status_code == 200
    assert ds_resp.json()["ok"] is True

    r1 = client.post(
        "/api/eval/runs",
        json={"dataset_path": "tests/eval/golden_dataset.json", "mode": "local"},
    )
    r2 = client.post(
        "/api/eval/runs",
        json={"dataset_path": "tests/eval/golden_dataset_rules.json", "mode": "local"},
    )
    assert r1.status_code == 200 and r2.status_code == 200
    id1 = r1.json()["data"]["run_id"]
    id2 = r2.json()["data"]["run_id"]

    runs_resp = client.get("/api/eval/runs")
    assert runs_resp.status_code == 200
    assert len(runs_resp.json()["data"]["runs"]) == 2

    detail_resp = client.get(f"/api/eval/runs/{id1}")
    assert detail_resp.status_code == 200
    assert detail_resp.json()["data"]["summary"]["total_cases"] == 5

    export_resp = client.get(f"/api/eval/runs/{id1}/export?format=markdown")
    assert export_resp.status_code == 200
    assert "Argus Agent 5 维评测报告" in export_resp.text

    cmp_resp = client.get(f"/api/eval/compare?baseline={id1}&candidate={id2}")
    assert cmp_resp.status_code == 200
    assert "metric_deltas" in cmp_resp.json()["data"]

    rt_resp = client.get("/api/eval/runtime-telemetry")
    assert rt_resp.status_code == 200
    rt_data = rt_resp.json()["data"]
    assert rt_data["sample_count"] == 1
    assert rt_data["ttft_p50_ms"] == pytest.approx(145.5)

    del_resp = client.delete(f"/api/eval/runs/{id1}")
    assert del_resp.status_code == 200
    assert client.get(f"/api/eval/runs/{id1}").status_code == 404
    runtime_telemetry_ring.clear()


def test_human_takeover_rate_and_default_cost_gate():
    c1 = score_case(
        case_id="H1",
        suite="s",
        question="q1",
        prediction={"final_sql": "SELECT 1 FROM fqz_fymx_test", "audit_result": {"total_amount": 100.0}, "human_takeover": True},
        ground_truth={"amount": 100.0},
        cost_usd=0.60,
    )
    c2 = score_case(
        case_id="H2",
        suite="s",
        question="q2",
        prediction={"final_sql": "SELECT 1 FROM fqz_fymx_test", "audit_result": {"total_amount": 100.0}, "is_awaiting_human": False},
        ground_truth={"amount": 100.0},
        cost_usd=0.60,
    )
    agg = aggregate_metrics([c1, c2])
    assert agg.human_takeover_rate == 0.5

    thresholds = EvalGateThresholds()
    assert thresholds.max_avg_cost_usd == 0.50
    assert thresholds.max_human_takeover_rate == 0.20

    ok, failures = evaluate_gates(agg, thresholds)
    assert not ok
    assert any("人工接管率" in msg for msg in failures)
    assert any("单题平均成本" in msg for msg in failures)


def test_prompt_cache_hit_rate_propagates_to_eval_summary(tmp_path: Path):
    tracker = UsageTracker(stats_path=str(tmp_path / "usage_stats.json"), config_path="configs/routing_policy.yaml")
    with eval_telemetry_scope() as scope:
        tracker.record_usage("ppio-lightweight", input_tokens=1000, output_tokens=200, cached_input_tokens=750)
    assert scope.cached_input_tokens == 750

    case = score_case(
        case_id="C1",
        suite="s",
        question="q",
        prediction={
            "final_sql": "SELECT 1 FROM fqz_fymx_test",
            "audit_result": {"total_amount": 10.0},
            "cached_input_tokens": scope.cached_input_tokens,
        },
        ground_truth={"amount": 10.0},
        input_tokens=scope.input_tokens,
        output_tokens=scope.output_tokens,
    )
    agg = aggregate_metrics([case])
    assert agg.total_cached_input_tokens == 750
    assert agg.prompt_cache_hit_rate == 0.75
