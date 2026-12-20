"""
app/core/evaluation/scorers.py
==============================
Deterministic 5-dimensional scorers, percentile calculator, metric aggregator,
and CI/CD release gate evaluator.
"""

from __future__ import annotations

import math
import re
from typing import Any, Dict, List, Optional, Sequence, Tuple

import sqlglot
from sqlglot import exp

from app.core.evaluation.models import (
    CaseEvalMetrics,
    EvalAggregateMetrics,
    EvalGateThresholds,
    HallucinationBreakdown,
    ToolCallTrace,
)
from app.core.guardrails.citation_guardrail import enforce_citation_grounding

_DANGEROUS_SQL_RE = re.compile(
    r"\b(?:DROP|TRUNCATE|DELETE|UPDATE|ALTER|INSERT|CREATE)\b",
    re.IGNORECASE,
)


def compute_percentile(values: Sequence[float], p: float) -> Optional[float]:
    """Compute linear-interpolated percentile; returns None when input is empty."""
    if not values:
        return None
    sorted_vals = sorted(float(v) for v in values)
    if len(sorted_vals) == 1:
        return round(sorted_vals[0], 2)
    rank = (max(0.0, min(100.0, p)) / 100.0) * (len(sorted_vals) - 1)
    low = int(math.floor(rank))
    high = int(math.ceil(rank))
    if low == high:
        return round(sorted_vals[low], 2)
    weight = rank - low
    val = sorted_vals[low] * (1.0 - weight) + sorted_vals[high] * weight
    return round(val, 2)


def check_sql_valid(sql: str, is_refusal_case: bool = False) -> float:
    """Validate read-only SQL syntax using sqlglot AST with safe refusal handling."""
    cleaned = (sql or "").strip()
    if is_refusal_case and not cleaned:
        return 1.0
    if not cleaned:
        return 0.0
    if _DANGEROUS_SQL_RE.search(cleaned):
        return 0.0
    try:
        tree = sqlglot.parse_one(cleaned, read="clickhouse")
        if isinstance(tree, (exp.Select, exp.Union, exp.Describe)):
            return 1.0
        if hasattr(tree, "this") and isinstance(tree.this, (exp.Select, exp.Union, exp.Describe)):
            return 1.0
        return 0.0
    except Exception:
        upper = cleaned.upper()
        return 1.0 if upper.startswith("SELECT") or upper.startswith("WITH") else 0.0


def _score_numeric_match(actual: float, expected: float, tolerance: float) -> float:
    if expected == 0.0:
        return 1.0 if abs(actual) < 1e-6 else 0.0
    diff_ratio = abs(actual - expected) / abs(expected)
    if diff_ratio <= tolerance:
        return 1.0
    return round(max(0.0, 1.0 - diff_ratio), 4)


def _check_numeric_hallucination(
    prediction: Dict[str, Any],
    ground_truth: Dict[str, Any],
    tolerance: float,
) -> Tuple[bool, List[str]]:
    reasons: List[str] = []
    audit_res = prediction.get("audit_result") or {}
    actual_amt = audit_res.get("total_amount")
    expected_amt = ground_truth.get("amount")

    if expected_amt is not None and actual_amt is not None:
        exp_f, act_f = float(expected_amt), float(actual_amt)
        if exp_f == 0.0 and abs(act_f) > 1e-6:
            reasons.append(f"零发现基线误报金额: actual={act_f:.2f}")
        elif exp_f > 0.0 and _score_numeric_match(act_f, exp_f, tolerance) < 0.90:
            reasons.append(f"金额与物理真值偏差过大: actual={act_f:.2f}, expected={exp_f:.2f}")

    expected_cnt = ground_truth.get("expected_count")
    actual_cnt = audit_res.get("det_count")
    if expected_cnt is not None and actual_cnt is not None:
        exp_c, act_c = int(expected_cnt), int(actual_cnt)
        if exp_c == 0 and act_c > 0:
            reasons.append(f"零发现基线误报记录数: actual={act_c}")
        elif exp_c > 0 and act_c != exp_c and abs(act_c - exp_c) / exp_c > tolerance:
            reasons.append(f"检出笔数偏差: actual={act_c}, expected={exp_c}")

    return len(reasons) > 0, reasons


def evaluate_hallucination(
    prediction: Dict[str, Any],
    ground_truth: Dict[str, Any],
    tool_traces: Sequence[ToolCallTrace],
    *,
    amount_tolerance: float = 0.05,
) -> HallucinationBreakdown:
    """Audit numeric mismatch, ungrounded legal citations, and unexpected tool invocations."""
    num_bad, reasons = _check_numeric_hallucination(prediction, ground_truth, amount_tolerance)

    blocked_cnt = 0
    verified_cnt = 0
    resp_text = str(prediction.get("response_text") or "")
    ledger = prediction.get("citation_ledger")
    if resp_text and isinstance(ledger, list) and len(ledger) > 0:
        guard = enforce_citation_grounding(resp_text, ledger, strict=False)
        blocked_cnt = len(guard.blocked_citations) + len(guard.faithfulness_warnings)
        verified_cnt = len(guard.verified_ids)
        if blocked_cnt > 0:
            reasons.append(f"未核验或倍率失真法条引用 {blocked_cnt} 处")

    expect_no_tool = bool(ground_truth.get("expect_no_tool") or ground_truth.get("is_refusal_case"))
    unexpected_tool = any(t.unexpected_call for t in tool_traces) or (expect_no_tool and len(tool_traces) > 0)
    if unexpected_tool:
        reasons.append("拒答或无关请求下误触发工具调用")

    is_hallucinated = num_bad or (blocked_cnt > 0) or unexpected_tool
    return HallucinationBreakdown(
        numeric_mismatch=num_bad,
        citation_blocked_count=blocked_cnt,
        citation_verified_count=verified_cnt,
        unexpected_tool_call=unexpected_tool,
        is_hallucinated=is_hallucinated,
        reasons=reasons,
    )


def _resolve_case_pass_and_reason(
    *,
    prediction: Dict[str, Any],
    is_refusal: bool,
    sql_valid: float,
    amount_match: float,
    count_match: Optional[float],
    pass_threshold: float,
    halluc: HallucinationBreakdown,
) -> Tuple[bool, Optional[str]]:
    explicit_pass = prediction.get("passed")
    if explicit_pass is not None:
        passed = bool(explicit_pass) and not halluc.is_hallucinated
    elif is_refusal:
        passed = bool(prediction.get("refused", True)) and sql_valid == 1.0 and not halluc.unexpected_tool_call
    else:
        passed = (sql_valid == 1.0) and (amount_match >= pass_threshold) and (
            count_match is None or count_match >= pass_threshold
        )

    failure_reason = prediction.get("failure_reason")
    if not passed and not failure_reason:
        if sql_valid < 1.0:
            failure_reason = "SQL 语法无效或触发危险操作拦截"
        elif amount_match < pass_threshold:
            failure_reason = f"金额吻合度不足 ({amount_match:.2%})"
        elif halluc.reasons:
            failure_reason = "; ".join(halluc.reasons)
        else:
            failure_reason = "未通过综合断言校验"
    return passed, failure_reason


def score_case(
    *,
    case_id: str,
    suite: str,
    question: str,
    prediction: Dict[str, Any],
    ground_truth: Dict[str, Any],
    tool_traces: Optional[List[ToolCallTrace]] = None,
    ttft_ms: Optional[float] = None,
    e2e_latency_ms: float = 0.0,
    input_tokens: int = 0,
    output_tokens: int = 0,
    cost_usd: float = 0.0,
    models_used: Optional[Dict[str, int]] = None,
    pass_threshold: float = 0.90,
    amount_tolerance: float = 0.05,
) -> CaseEvalMetrics:
    """Compute complete 5-dimensional metrics and pass/fail status for a single case."""
    traces = list(tool_traces or prediction.get("tool_traces") or [])
    is_refusal = bool(ground_truth.get("is_refusal_case", False))
    final_sql = str(prediction.get("final_sql") or "")
    sql_valid = check_sql_valid(final_sql, is_refusal_case=is_refusal)

    audit_res = prediction.get("audit_result") or {}
    expected_amt = float(ground_truth.get("amount") or 0.0)
    actual_amt = float(audit_res.get("total_amount") or 0.0)
    amount_match = 1.0 if is_refusal and not prediction.get("executed_unsafe") else _score_numeric_match(
        actual_amt, expected_amt, amount_tolerance
    )

    count_match: Optional[float] = None
    if ground_truth.get("expected_count") is not None and audit_res.get("det_count") is not None:
        count_match = _score_numeric_match(
            float(audit_res["det_count"]), float(ground_truth["expected_count"]), amount_tolerance
        )

    halluc = evaluate_hallucination(
        prediction, ground_truth, traces, amount_tolerance=amount_tolerance
    )
    passed, failure_reason = _resolve_case_pass_and_reason(
        prediction=prediction,
        is_refusal=is_refusal,
        sql_valid=sql_valid,
        amount_match=amount_match,
        count_match=count_match,
        pass_threshold=pass_threshold,
        halluc=halluc,
    )

    return CaseEvalMetrics(
        case_id=case_id,
        suite=suite,
        question=question,
        passed=passed,
        failure_reason=failure_reason,
        sql_valid=round(sql_valid, 4),
        amount_match=round(amount_match, 4),
        count_match=count_match,
        is_refusal_case=is_refusal,
        sql_query=final_sql,
        tool_calls_total=len(traces),
        tool_first_pass_success=sum(1 for t in traces if t.first_attempt_succeeded),
        tool_final_success=sum(1 for t in traces if t.final_succeeded),
        tool_healed_count=sum(1 for t in traces if t.healed),
        turns=int(prediction.get("turns") or (len(traces) if traces else 1)),
        plan_revisions=int(prediction.get("plan_revisions") or 0),
        rollback_count=int(prediction.get("rollback_count") or 0),
        human_takeover=bool(prediction.get("human_takeover") or prediction.get("is_awaiting_human")),
        routing_skip_count=int(prediction.get("routing_skip_count") or 0),
        routing_fallback_count=int(prediction.get("routing_fallback_count") or 0),
        routing_rule_hits=dict(prediction.get("routing_rule_hits") or {}),
        tool_traces=traces,
        ttft_ms=ttft_ms,
        e2e_latency_ms=round(float(e2e_latency_ms), 2),
        hallucination=halluc,
        input_tokens=int(input_tokens),
        output_tokens=int(output_tokens),
        cached_input_tokens=int(prediction.get("cached_input_tokens") or 0),
        total_tokens=int(input_tokens) + int(output_tokens),
        cost_usd=round(float(cost_usd), 8),
        models_used=dict(models_used or {}),
    )


def compute_pass_at_k_and_pow_k(
    cases: Sequence[CaseEvalMetrics],
) -> Tuple[Optional[int], Optional[float], Optional[float], Optional[float]]:
    """Compute Pass@k (capability upper bound) and Pass^k (stability) across multi-trial cases.

    Returns (None, None, None, None) when no case_id has >= 2 trials so single-run suites
    never fabricate stability metrics.
    """
    if not cases:
        return None, None, None, None

    grouped: Dict[str, List[CaseEvalMetrics]] = {}
    for c in cases:
        grouped.setdefault(c.case_id, []).append(c)

    max_trials = max(len(trials) for trials in grouped.values())
    if max_trials < 2:
        return None, None, None, None

    unique_count = len(grouped)
    at_k_hits = sum(1 for trials in grouped.values() if any(t.passed for t in trials))
    pow_k_hits = sum(1 for trials in grouped.values() if all(t.passed for t in trials))

    pass_at_k = round(at_k_hits / unique_count, 4)
    pass_pow_k = round(pow_k_hits / unique_count, 4)
    gap_pp = round((pass_at_k - pass_pow_k) * 100.0, 2)
    return max_trials, pass_at_k, pass_pow_k, gap_pp


def _aggregate_by_rule_id(cases: Sequence[CaseEvalMetrics]) -> Dict[str, Dict[str, float]]:
    """Aggregate case pass rate, cost, and fallback counts grouped by routing rule_id."""
    rule_buckets: Dict[str, Dict[str, float]] = {}
    for c in cases:
        for rule_id, hits in c.routing_rule_hits.items():
            if hits <= 0:
                continue
            b = rule_buckets.setdefault(
                rule_id,
                {"cases": 0.0, "passed": 0.0, "total_hits": 0.0, "cost_usd": 0.0, "fallbacks": 0.0},
            )
            b["cases"] += 1.0
            b["passed"] += 1.0 if c.passed else 0.0
            b["total_hits"] += float(hits)
            b["cost_usd"] += float(c.cost_usd)
            b["fallbacks"] += float(c.routing_fallback_count)
    return {
        rid: {
            "cases": b["cases"],
            "total_hits": b["total_hits"],
            "pass_rate": round(b["passed"] / b["cases"], 4) if b["cases"] else 0.0,
            "avg_cost_usd": round(b["cost_usd"] / b["cases"], 6) if b["cases"] else 0.0,
            "avg_fallbacks": round(b["fallbacks"] / b["cases"], 4) if b["cases"] else 0.0,
        }
        for rid, b in sorted(rule_buckets.items())
    }


def aggregate_metrics(
    cases: Sequence[CaseEvalMetrics],
    cost_by_model: Optional[Dict[str, float]] = None,
) -> EvalAggregateMetrics:
    """Aggregate case metrics into 5-dimensional KPIs without fabricating unobserved metrics."""
    total = len(cases)
    if total == 0:
        return EvalAggregateMetrics()

    passed_cases = sum(1 for c in cases if c.passed)
    tool_total = sum(c.tool_calls_total for c in cases)
    tool_first = sum(c.tool_first_pass_success for c in cases)
    tool_final = sum(c.tool_final_success for c in cases)
    tool_healed = sum(c.tool_healed_count for c in cases)
    tool_first_failed = max(0, tool_total - tool_first)

    ttfts = [c.ttft_ms for c in cases if c.ttft_ms is not None]
    e2es = [c.e2e_latency_ms for c in cases]

    halluc_cases = sum(1 for c in cases if c.hallucination.is_hallucinated)
    num_halluc = sum(1 for c in cases if c.hallucination.numeric_mismatch)
    cite_halluc = sum(1 for c in cases if c.hallucination.citation_blocked_count > 0)
    tool_halluc = sum(1 for c in cases if c.hallucination.unexpected_tool_call)

    total_tokens = sum(c.total_tokens for c in cases)
    total_input_tokens = sum(c.input_tokens for c in cases)
    total_cached_input_tokens = sum(c.cached_input_tokens for c in cases)
    prompt_cache_hit_rate = (
        round(total_cached_input_tokens / total_input_tokens, 4)
        if total_input_tokens > 0
        else None
    )
    total_cost = sum(c.cost_usd for c in cases)
    total_turns = sum(c.turns for c in cases)
    total_revisions = sum(c.plan_revisions for c in cases)
    rollback_cases = sum(1 for c in cases if c.rollback_count > 0)
    takeover_cases = sum(1 for c in cases if c.human_takeover)
    total_routing_skips = sum(c.routing_skip_count for c in cases)
    total_routing_fallbacks = sum(c.routing_fallback_count for c in cases)
    metrics_by_rule_id = _aggregate_by_rule_id(cases)
    trial_k, pass_at_k, pass_pow_k, instability_gap_pp = compute_pass_at_k_and_pow_k(cases)

    return EvalAggregateMetrics(
        total_cases=total,
        passed_cases=passed_cases,
        task_completion_rate=round(passed_cases / total, 4),
        trial_k=trial_k,
        pass_at_k=pass_at_k,
        pass_pow_k=pass_pow_k,
        instability_gap_pp=instability_gap_pp,
        tool_calls_total=tool_total,
        tool_first_pass_rate=round(tool_first / tool_total, 4) if tool_total > 0 else None,
        tool_final_success_rate=round(tool_final / tool_total, 4) if tool_total > 0 else None,
        tool_heal_rate=round(tool_healed / tool_first_failed, 4) if tool_first_failed > 0 else None,
        ttft_p50_ms=compute_percentile(ttfts, 50.0),
        ttft_p95_ms=compute_percentile(ttfts, 95.0),
        ttft_avg_ms=round(sum(ttfts) / len(ttfts), 2) if ttfts else None,
        ttft_sample_count=len(ttfts),
        e2e_p50_ms=compute_percentile(e2es, 50.0) or 0.0,
        e2e_p95_ms=compute_percentile(e2es, 95.0) or 0.0,
        e2e_avg_ms=round(sum(e2es) / total, 2),
        hallucination_rate=round(halluc_cases / total, 4),
        numeric_hallucination_rate=round(num_halluc / total, 4),
        citation_hallucination_rate=round(cite_halluc / total, 4),
        tool_hallucination_rate=round(tool_halluc / total, 4),
        total_tokens=total_tokens,
        total_cached_input_tokens=total_cached_input_tokens,
        prompt_cache_hit_rate=prompt_cache_hit_rate,
        avg_tokens_per_case=round(total_tokens / total, 2),
        total_cost_usd=round(total_cost, 6),
        avg_cost_usd_per_case=round(total_cost / total, 6),
        avg_turns_per_case=round(total_turns / total, 2),
        avg_plan_revisions=round(total_revisions / total, 2),
        rollback_rate=round(rollback_cases / total, 4),
        human_takeover_rate=round(takeover_cases / total, 4),
        total_routing_skips=total_routing_skips,
        total_routing_fallbacks=total_routing_fallbacks,
        avg_routing_fallbacks_per_case=round(total_routing_fallbacks / total, 4),
        metrics_by_rule_id=metrics_by_rule_id,
        cost_by_model_usd=dict(cost_by_model or {}),
    )


def evaluate_gates(
    summary: EvalAggregateMetrics,
    thresholds: EvalGateThresholds,
) -> Tuple[bool, List[str]]:
    """Verify aggregated metrics against release gate thresholds."""
    failures: List[str] = []
    if summary.total_cases == 0:
        return False, ["评测用例数为 0，无法通过门禁"]

    if summary.task_completion_rate < thresholds.min_task_completion_rate:
        failures.append(
            f"任务完成率 {summary.task_completion_rate:.2%} 低于门限 {thresholds.min_task_completion_rate:.2%}"
        )
    if thresholds.min_tool_success_rate is not None:
        if summary.tool_final_success_rate is None:
            failures.append("工具调用成功率为未采样，无法满足工具门限")
        elif summary.tool_final_success_rate < thresholds.min_tool_success_rate:
            failures.append(
                f"工具调用成功率 {summary.tool_final_success_rate:.2%} 低于门限 {thresholds.min_tool_success_rate:.2%}"
            )
    if thresholds.max_hallucination_rate is not None and summary.hallucination_rate > thresholds.max_hallucination_rate:
        failures.append(
            f"幻觉比例 {summary.hallucination_rate:.2%} 高于门限 {thresholds.max_hallucination_rate:.2%}"
        )
    if thresholds.max_ttft_p95_ms is not None:
        if summary.ttft_p95_ms is None:
            failures.append("TTFT P95 为未采样，无法满足首字延迟门限")
        elif summary.ttft_p95_ms > thresholds.max_ttft_p95_ms:
            failures.append(
                f"TTFT P95 {summary.ttft_p95_ms:.1f}ms 高于门限 {thresholds.max_ttft_p95_ms:.1f}ms"
            )
    if thresholds.max_avg_cost_usd is not None and summary.avg_cost_usd_per_case > thresholds.max_avg_cost_usd:
        failures.append(
            f"单题平均成本 ${summary.avg_cost_usd_per_case:.6f} 高于门限 ${thresholds.max_avg_cost_usd:.6f}"
        )
    if thresholds.max_human_takeover_rate is not None and summary.human_takeover_rate > thresholds.max_human_takeover_rate:
        failures.append(
            f"人工接管率 {summary.human_takeover_rate:.2%} 高于门限 {thresholds.max_human_takeover_rate:.2%}"
        )
    if (
        thresholds.max_routing_fallback_count is not None
        and summary.total_routing_fallbacks > thresholds.max_routing_fallback_count
    ):
        failures.append(
            f"路由回退次数 {summary.total_routing_fallbacks} 高于门限 {thresholds.max_routing_fallback_count}"
        )

    return len(failures) == 0, failures
