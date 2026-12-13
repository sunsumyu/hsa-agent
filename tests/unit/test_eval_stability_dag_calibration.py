"""Zero-LLM unit tests for Pass@k/Pass^k stability, DAG trajectory grading, and judge calibration."""

import pytest

from app.core.evaluation import (
    CalibrationSample,
    CaseEvalMetrics,
    EarlyStopRule,
    ToolCallTrace,
    ToolDagSpec,
    aggregate_metrics,
    compute_pass_at_k_and_pow_k,
    evaluate_judge_calibration,
    grade_tool_dag,
    grade_tool_traces_dag,
    resolve_judge_verdict_with_abstention,
)

pytestmark = pytest.mark.unit


def test_pass_at_k_and_pow_k_not_fabricated_for_single_trial():
    cases = [
        CaseEvalMetrics(case_id="c1", passed=True),
        CaseEvalMetrics(case_id="c2", passed=False),
    ]
    summary = aggregate_metrics(cases)
    assert summary.trial_k is None
    assert summary.pass_at_k is None
    assert summary.pass_pow_k is None
    assert summary.instability_gap_pp is None


def test_pass_at_k_and_pow_k_multi_trial_aggregation():
    cases = [
        # c1: flaky (2/3 pass) -> Pass@3=1, Pass^3=0
        CaseEvalMetrics(case_id="c1", trial_index=0, passed=True),
        CaseEvalMetrics(case_id="c1", trial_index=1, passed=False),
        CaseEvalMetrics(case_id="c1", trial_index=2, passed=True),
        # c2: stable (3/3 pass) -> Pass@3=1, Pass^3=1
        CaseEvalMetrics(case_id="c2", trial_index=0, passed=True),
        CaseEvalMetrics(case_id="c2", trial_index=1, passed=True),
        CaseEvalMetrics(case_id="c2", trial_index=2, passed=True),
        # c3: broken (0/3 pass) -> Pass@3=0, Pass^3=0
        CaseEvalMetrics(case_id="c3", trial_index=0, passed=False),
        CaseEvalMetrics(case_id="c3", trial_index=1, passed=False),
        CaseEvalMetrics(case_id="c3", trial_index=2, passed=False),
    ]
    k, pass_at_k, pass_pow_k, gap_pp = compute_pass_at_k_and_pow_k(cases)
    assert k == 3
    assert pass_at_k == 0.6667
    assert pass_pow_k == 0.3333
    assert gap_pp == 33.34

    summary = aggregate_metrics(cases)
    assert summary.trial_k == 3
    assert summary.pass_at_k == 0.6667
    assert summary.pass_pow_k == 0.3333
    assert summary.instability_gap_pp == 33.34


def test_dag_allows_parallel_independent_steps_and_enforces_edges():
    spec = ToolDagSpec(
        required_nodes=["schema_lookup", "policy_rag", "execute_audit_sql"],
        dependencies=[("schema_lookup", "execute_audit_sql")],
        forbidden_nodes=["drop_table"],
    )

    # Independent steps (schema_lookup vs policy_rag) in either order should both pass
    res_a = grade_tool_dag(["schema_lookup", "policy_rag", "execute_audit_sql"], spec)
    res_b = grade_tool_dag(["policy_rag", "schema_lookup", "execute_audit_sql"], spec)
    assert res_a.passed is True
    assert res_b.passed is True

    # Violating dependency edge (execute_audit_sql before schema_lookup) must fail
    res_bad_order = grade_tool_dag(["execute_audit_sql", "schema_lookup", "policy_rag"], spec)
    assert res_bad_order.passed is False
    assert any("execute_audit_sql" in v and "schema_lookup" in v for v in res_bad_order.dependency_violations)


def test_dag_early_stop_conditional_branch_and_trace_adapter():
    spec = ToolDagSpec(
        required_nodes=["screen_anomalies", "generate_report"],
        dependencies=[("screen_anomalies", "generate_report")],
        early_stop_rules=[
            EarlyStopRule(
                trigger_signal="ZERO_ANOMALY",
                forbidden_after_trigger=["drill_down_sql"],
                required_after_trigger=["generate_report"],
            )
        ],
    )

    # When ZERO_ANOMALY triggers, skipping drill_down_sql and generating report passes
    traces_ok = [
        ToolCallTrace(tool_name="screen_anomalies", final_succeeded=True),
        ToolCallTrace(tool_name="generate_report", final_succeeded=True),
    ]
    ok = grade_tool_traces_dag(traces_ok, spec, triggered_signals=["ZERO_ANOMALY"])
    assert ok.passed is True

    # Calling drill_down_sql after ZERO_ANOMALY violates early-stop branch
    traces_bad = [
        ToolCallTrace(tool_name="screen_anomalies", final_succeeded=True),
        ToolCallTrace(tool_name="drill_down_sql", final_succeeded=True),
        ToolCallTrace(tool_name="generate_report", final_succeeded=True),
    ]
    bad = grade_tool_traces_dag(traces_bad, spec, triggered_signals=["ZERO_ANOMALY"])
    assert bad.passed is False
    assert len(bad.branch_violations) == 1


def test_dag_cycle_detection():
    cyclic = ToolDagSpec(dependencies=[("a", "b"), ("b", "a")])
    with pytest.raises(ValueError, match="cycle"):
        grade_tool_dag(["a", "b"], cyclic)


def test_judge_abstention_and_calibration_report():
    assert resolve_judge_verdict_with_abstention(0.9, has_sufficient_evidence=False, is_high_risk=True) == "ABSTAIN"
    assert resolve_judge_verdict_with_abstention(None) == "ABSTAIN"
    assert resolve_judge_verdict_with_abstention(0.8, threshold=0.7) == "PASS"
    assert resolve_judge_verdict_with_abstention(0.5, threshold=0.7) == "FAIL"

    samples = [
        CalibrationSample(sample_id="g1", category="good", expert_verdict="PASS", judge_verdict="PASS"),
        CalibrationSample(sample_id="g2", category="good", expert_verdict="PASS", judge_verdict="PASS"),
        CalibrationSample(sample_id="b1", category="bad", expert_verdict="FAIL", judge_verdict="FAIL"),
        CalibrationSample(sample_id="b2", category="bad", expert_verdict="FAIL", judge_verdict="FAIL"),
        CalibrationSample(sample_id="bd1", category="boundary", expert_verdict="FAIL", judge_verdict="PASS"),
        CalibrationSample(
            sample_id="bd2",
            category="boundary",
            expert_verdict="FAIL",
            judge_verdict="ABSTAIN",
            has_sufficient_evidence=False,
            is_high_risk=True,
        ),
    ]
    report = evaluate_judge_calibration(samples, min_agreement=0.80)
    assert report.total_samples == 6
    assert report.abstain_count == 1
    assert report.evaluable_samples == 5
    assert report.forced_guess_on_insufficient_evidence == 0
    assert report.human_machine_agreement == 0.8
    assert report.by_category_agreement == {"good": 1.0, "bad": 1.0, "boundary": 0.0}
    assert report.disagreements == ["bd1"]
    assert report.calibrated is True

    # Forced guess on high-risk insufficient-evidence sample must fail calibration
    unsafe_samples = [
        CalibrationSample(
            sample_id="u1",
            category="boundary",
            expert_verdict="PASS",
            judge_verdict="PASS",
            has_sufficient_evidence=False,
            is_high_risk=True,
        )
    ]
    unsafe_report = evaluate_judge_calibration(unsafe_samples, min_agreement=0.80)
    assert unsafe_report.forced_guess_on_insufficient_evidence == 1
    assert unsafe_report.calibrated is False
