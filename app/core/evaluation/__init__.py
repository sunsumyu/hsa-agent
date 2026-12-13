"""
app/core/evaluation/__init__.py
===============================
Public exports for the Argus 5-dimensional Evaluation Workbench.
"""

from app.core.evaluation.calibration import (
    CalibrationReport,
    CalibrationSample,
    evaluate_judge_calibration,
    resolve_judge_verdict_with_abstention,
)
from app.core.evaluation.dag_grader import (
    DagGradeResult,
    EarlyStopRule,
    ToolDagSpec,
    grade_tool_dag,
    grade_tool_traces_dag,
)
from app.core.evaluation.models import (
    CaseEvalMetrics,
    EvalAggregateMetrics,
    EvalGateThresholds,
    EvalRunDiff,
    EvalRunReport,
    EvalRunSummaryItem,
    HallucinationBreakdown,
    RuntimeRequestSample,
    ToolCallTrace,
)
from app.core.evaluation.runner import EvaluationSuiteRunner
from app.core.evaluation.scorers import (
    aggregate_metrics,
    check_sql_valid,
    compute_pass_at_k_and_pow_k,
    compute_percentile,
    evaluate_gates,
    evaluate_hallucination,
    score_case,
)
from app.core.evaluation.store import EvalHistoryStore
from app.core.evaluation.telemetry import (
    EvalTelemetryScope,
    RuntimeTelemetryRing,
    eval_telemetry_scope,
    get_active_eval_scope,
    mark_active_first_token,
    record_active_llm_usage,
    record_active_tool_call,
    runtime_telemetry_ring,
)

__all__ = [
    "CalibrationReport",
    "CalibrationSample",
    "CaseEvalMetrics",
    "DagGradeResult",
    "EarlyStopRule",
    "EvalAggregateMetrics",
    "EvalGateThresholds",
    "EvalHistoryStore",
    "EvalRunDiff",
    "EvalRunReport",
    "EvalRunSummaryItem",
    "EvalTelemetryScope",
    "EvaluationSuiteRunner",
    "HallucinationBreakdown",
    "RuntimeRequestSample",
    "RuntimeTelemetryRing",
    "ToolCallTrace",
    "ToolDagSpec",
    "aggregate_metrics",
    "check_sql_valid",
    "compute_pass_at_k_and_pow_k",
    "compute_percentile",
    "eval_telemetry_scope",
    "evaluate_gates",
    "evaluate_hallucination",
    "evaluate_judge_calibration",
    "get_active_eval_scope",
    "grade_tool_dag",
    "grade_tool_traces_dag",
    "mark_active_first_token",
    "record_active_llm_usage",
    "record_active_tool_call",
    "resolve_judge_verdict_with_abstention",
    "runtime_telemetry_ring",
    "score_case",
]
