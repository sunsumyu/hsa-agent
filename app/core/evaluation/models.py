"""
app/core/evaluation/models.py
=============================
Pydantic v2 contracts for the 5-dimensional Agent Evaluation Workbench:
task completion, tool-call reliability, latency (TTFT + E2E), hallucination breakdown,
and token/USD cost attribution.
"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Dict, List, Literal, Optional

from pydantic import BaseModel, Field


def utc_now_iso() -> str:
    """Return current UTC timestamp in ISO-8601 format."""
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


class ToolCallTrace(BaseModel):
    """Per-invocation trace capturing first-pass vs auto-healed outcome."""

    tool_name: str
    first_attempt_succeeded: bool = True
    final_succeeded: bool = True
    healed: bool = False
    error_type: Optional[str] = None
    latency_ms: float = 0.0
    unexpected_call: bool = False


class HallucinationBreakdown(BaseModel):
    """Deterministic multi-source hallucination audit per evaluated case."""

    numeric_mismatch: bool = False
    citation_blocked_count: int = 0
    citation_verified_count: int = 0
    unexpected_tool_call: bool = False
    is_hallucinated: bool = False
    reasons: List[str] = Field(default_factory=list)


class CaseEvalMetrics(BaseModel):
    """Complete 5-dimensional evaluation record for a single test case."""

    case_id: str
    trial_index: int = 0
    suite: str = "default"
    question: str = ""
    passed: bool
    failure_reason: Optional[str] = None
    sql_valid: float = 0.0
    amount_match: float = 0.0
    count_match: Optional[float] = None
    is_refusal_case: bool = False
    sql_query: str = ""
    tool_calls_total: int = 0
    tool_first_pass_success: int = 0
    tool_final_success: int = 0
    tool_healed_count: int = 0
    turns: int = 0
    plan_revisions: int = 0
    rollback_count: int = 0
    human_takeover: bool = False
    routing_skip_count: int = 0
    routing_fallback_count: int = 0
    routing_rule_hits: Dict[str, int] = Field(default_factory=dict)
    tool_traces: List[ToolCallTrace] = Field(default_factory=list)
    ttft_ms: Optional[float] = None
    e2e_latency_ms: float = 0.0
    hallucination: HallucinationBreakdown = Field(default_factory=HallucinationBreakdown)
    input_tokens: int = 0
    output_tokens: int = 0
    cached_input_tokens: int = 0
    total_tokens: int = 0
    cost_usd: float = 0.0
    models_used: Dict[str, int] = Field(default_factory=dict)
    timestamp: str = Field(default_factory=utc_now_iso)


class EvalAggregateMetrics(BaseModel):
    """Aggregated 5-dimensional KPIs; unobserved denominators remain None (never faked)."""

    total_cases: int = 0
    passed_cases: int = 0
    task_completion_rate: float = 0.0

    trial_k: Optional[int] = None
    pass_at_k: Optional[float] = None
    pass_pow_k: Optional[float] = None
    instability_gap_pp: Optional[float] = None

    tool_calls_total: int = 0
    tool_first_pass_rate: Optional[float] = None
    tool_final_success_rate: Optional[float] = None
    tool_heal_rate: Optional[float] = None

    ttft_p50_ms: Optional[float] = None
    ttft_p95_ms: Optional[float] = None
    ttft_avg_ms: Optional[float] = None
    ttft_sample_count: int = 0
    e2e_p50_ms: float = 0.0
    e2e_p95_ms: float = 0.0
    e2e_avg_ms: float = 0.0

    hallucination_rate: float = 0.0
    numeric_hallucination_rate: float = 0.0
    citation_hallucination_rate: float = 0.0
    tool_hallucination_rate: float = 0.0

    total_tokens: int = 0
    total_cached_input_tokens: int = 0
    prompt_cache_hit_rate: Optional[float] = None
    avg_tokens_per_case: float = 0.0
    total_cost_usd: float = 0.0
    avg_cost_usd_per_case: float = 0.0
    avg_turns_per_case: float = 0.0
    avg_plan_revisions: float = 0.0
    rollback_rate: float = 0.0
    human_takeover_rate: float = 0.0
    total_routing_skips: int = 0
    total_routing_fallbacks: int = 0
    avg_routing_fallbacks_per_case: float = 0.0
    metrics_by_rule_id: Dict[str, Dict[str, float]] = Field(default_factory=dict)
    cost_by_model_usd: Dict[str, float] = Field(default_factory=dict)


class EvalGateThresholds(BaseModel):
    """Configurable CI/CD release gate thresholds."""

    min_task_completion_rate: float = Field(default=0.90, ge=0.0, le=1.0)
    min_tool_success_rate: Optional[float] = Field(default=None, ge=0.0, le=1.0)
    max_hallucination_rate: Optional[float] = Field(default=0.05, ge=0.0, le=1.0)
    max_ttft_p95_ms: Optional[float] = Field(default=None, ge=0.0)
    max_avg_cost_usd: Optional[float] = Field(default=0.50, ge=0.0)
    max_human_takeover_rate: Optional[float] = Field(default=0.20, ge=0.0, le=1.0)
    max_routing_fallback_count: Optional[int] = Field(default=None, ge=0)


class EvalRunReport(BaseModel):
    """Persisted evaluation run artifact with gate decision and per-case diagnostics."""

    run_id: str
    suite_name: str
    mode: Literal["local", "live", "legal", "imported"]
    dataset_path: str
    created_at: str = Field(default_factory=utc_now_iso)
    thresholds: EvalGateThresholds = Field(default_factory=EvalGateThresholds)
    gate_passed: bool = False
    gate_failures: List[str] = Field(default_factory=list)
    summary: EvalAggregateMetrics = Field(default_factory=EvalAggregateMetrics)
    cases: List[CaseEvalMetrics] = Field(default_factory=list)


class EvalRunSummaryItem(BaseModel):
    """Lightweight run metadata row returned by list_runs()."""

    run_id: str
    suite_name: str
    mode: Literal["local", "live", "legal", "imported"]
    dataset_path: str
    created_at: str
    gate_passed: bool
    summary: EvalAggregateMetrics


class EvalRunDiff(BaseModel):
    """Before/After regression diff comparing two persisted evaluation runs."""

    baseline_run_id: str
    candidate_run_id: str
    metric_deltas: Dict[str, Optional[float]] = Field(default_factory=dict)
    newly_regressed_cases: List[str] = Field(default_factory=list)
    newly_fixed_cases: List[str] = Field(default_factory=list)
    gate_changed: str = "UNCHANGED"


class RuntimeRequestSample(BaseModel):
    """Single live traffic request telemetry sample for online observability."""

    session_id: str
    model_id: str = "unknown"
    ttft_ms: Optional[float] = None
    e2e_latency_ms: float = 0.0
    tool_calls_total: int = 0
    tool_success_count: int = 0
    total_tokens: int = 0
    cost_usd: float = 0.0
    active_capabilities: List[str] = Field(default_factory=list)
    timestamp: str = Field(default_factory=utc_now_iso)
