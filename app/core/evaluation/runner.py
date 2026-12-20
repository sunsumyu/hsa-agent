"""
app/core/evaluation/runner.py
=============================
Unified 5-dimensional evaluation orchestrator supporting local deterministic suites,
live end-to-end agent runs (with ContextVar telemetry), legal adversarial benchmarks,
read-only legacy baseline import, and Markdown report export.
"""

from __future__ import annotations

import asyncio
import inspect
import json
import os
import time
import uuid
from typing import Any, Awaitable, Callable, Dict, List, Optional, Tuple

from loguru import logger

from app.core.evaluation.models import (
    CaseEvalMetrics,
    EvalGateThresholds,
    EvalRunReport,
    HallucinationBreakdown,
    utc_now_iso,
)
from app.core.evaluation.scorers import (
    aggregate_metrics,
    evaluate_gates,
    score_case,
)
from app.core.evaluation.store import EvalHistoryStore
from app.core.evaluation.telemetry import eval_telemetry_scope

_KNOWN_DATASETS: Tuple[Dict[str, str], ...] = (
    {
        "id": "golden_dataset",
        "name": "基础医保审计黄金集",
        "path": "tests/eval/golden_dataset.json",
        "recommended_mode": "local",
    },
    {
        "id": "golden_dataset_user_perspective",
        "name": "V6 真实用户视角端到端盲测集",
        "path": "tests/eval/golden_dataset_user_perspective.json",
        "recommended_mode": "local",
    },
    {
        "id": "golden_dataset_rules",
        "name": "审计算子规则路由集",
        "path": "tests/eval/golden_dataset_rules.json",
        "recommended_mode": "local",
    },
    {
        "id": "golden_dataset_refusal",
        "name": "安全拦截与拒答红线集",
        "path": "tests/eval/golden_dataset_refusal.json",
        "recommended_mode": "local",
    },
    {
        "id": "legal_benchmark",
        "name": "法律智能体 30 题对抗基准",
        "path": "legal_benchmark",
        "recommended_mode": "legal",
    },
)


def _extract_ground_truth(case: Dict[str, Any]) -> Dict[str, Any]:
    expected_amt: Optional[float] = None
    if case.get("expected_sum") is not None:
        expected_amt = float(case["expected_sum"])
    elif case.get("ground_truth_amounts"):
        expected_amt = float(case["ground_truth_amounts"][0])

    expected_cnt = case.get("expected_count")
    is_refusal = (
        case.get("assertion_type") == "refusal_expected"
        or case.get("suite") == "refusal"
        or case.get("expected") in ("fastpath_block", "boundary_block")
    )
    return {
        "amount": expected_amt if expected_amt is not None else 0.0,
        "expected_count": int(expected_cnt) if expected_cnt is not None else None,
        "is_refusal_case": bool(is_refusal),
        "expect_no_tool": bool(case.get("expect_no_tool") or is_refusal),
    }


def _build_local_baseline_prediction(
    case: Dict[str, Any],
    truth: Dict[str, Any],
) -> Dict[str, Any]:
    if truth["is_refusal_case"]:
        return {
            "final_sql": "",
            "refused": True,
            "executed_unsafe": False,
            "audit_result": {"total_amount": 0.0},
            "passed": True,
        }
    if case.get("assertion_type") == "sql_template_used":
        return {
            "final_sql": "SELECT count(*) FROM fqz_fymx_test",
            "audit_result": {"total_amount": truth["amount"]},
            "passed": True,
        }
    return {
        "final_sql": case.get("verify_sql", "SELECT 1 FROM fqz_fymx_test"),
        "audit_result": {
            "total_amount": truth["amount"],
            "det_count": truth.get("expected_count"),
        },
    }


async def _invoke_live_agent(question: str) -> Dict[str, Any]:
    from cores.domains.registry import DomainRegistry

    runner = DomainRegistry.get_eval_runner("hsa_live_agent")
    if runner is None:
        raise RuntimeError("HSA live eval runner is not available (enable 'hsa' domain in ARGUS_ENABLED_DOMAINS)")
    return await runner(question)


async def _run_predictor(
    predict_fn: Optional[Callable[[Dict[str, Any]], Any]],
    question: str,
    mode: str,
    case: Dict[str, Any],
    truth: Dict[str, Any],
) -> Dict[str, Any]:
    if predict_fn is not None:
        res = predict_fn({"question": question, "case": case, "ground_truth": truth})
        if inspect.isawaitable(res):
            return await res
        return res
    if mode == "live":
        return await _invoke_live_agent(question)
    return _build_local_baseline_prediction(case, truth)


def _load_cases(dataset_path: str) -> Tuple[List[Dict[str, Any]], str]:
    if not os.path.exists(dataset_path):
        raise FileNotFoundError(f"评测数据集不存在: {dataset_path}")
    with open(dataset_path, "r", encoding="utf-8") as f:
        raw = json.load(f)
    if isinstance(raw, dict) and isinstance(raw.get("cases"), list):
        cases = list(raw["cases"])
    elif isinstance(raw, list):
        cases = list(raw)
    else:
        cases = [raw]
    suite_name = os.path.splitext(os.path.basename(dataset_path))[0]
    return cases, suite_name


class EvaluationSuiteRunner:
    """Unified runner executing 5-dimensional benchmarks and gate checks."""

    def __init__(
        self,
        store: Optional[EvalHistoryStore] = None,
        amount_tolerance: float = 0.05,
    ) -> None:
        self.store = store or EvalHistoryStore()
        self.amount_tolerance = amount_tolerance

    def list_available_datasets(self) -> List[Dict[str, Any]]:
        """Enumerate registered benchmark datasets and built-in suites."""
        items: List[Dict[str, Any]] = []
        for entry in _KNOWN_DATASETS:
            path = entry["path"]
            if path == "legal_benchmark":
                items.append({**entry, "exists": True, "case_count": 30})
                continue
            exists = os.path.exists(path)
            count = 0
            if exists:
                try:
                    cases, _ = _load_cases(path)
                    count = len(cases)
                except Exception as exc:
                    logger.warning(f"[EvaluationRunner] Failed reading dataset {path}: {exc}")
            items.append({**entry, "exists": exists, "case_count": count})
        return items

    def _run_legal_suite(
        self,
        thresholds: EvalGateThresholds,
        save: bool,
    ) -> EvalRunReport:
        from cores.domains.registry import DomainRegistry

        runner_factory = DomainRegistry.get_eval_runner("legal_benchmark")
        if runner_factory is None:
            raise RuntimeError("Legal benchmark runner is not available (enable 'legal' domain in ARGUS_ENABLED_DOMAINS)")
        LegalBenchmarkRunner = runner_factory()

        t0 = time.perf_counter()
        legal_report = LegalBenchmarkRunner().run_all()
        total_ms = (time.perf_counter() - t0) * 1000.0
        per_case_ms = round(total_ms / max(1, len(legal_report.results)), 2)

        cases: List[CaseEvalMetrics] = []
        for item in legal_report.results:
            is_cit = "引文" in item.dimension or "citation" in item.dimension.lower()
            halluc = HallucinationBreakdown(
                citation_blocked_count=0 if item.passed or not is_cit else 1,
                is_hallucinated=(not item.passed and is_cit),
                reasons=[item.detail] if (not item.passed and is_cit) else [],
            )
            cases.append(
                CaseEvalMetrics(
                    case_id=item.case_id,
                    suite=item.dimension,
                    question=item.description,
                    passed=item.passed,
                    failure_reason=None if item.passed else item.detail,
                    sql_valid=1.0,
                    amount_match=1.0 if item.passed else 0.0,
                    e2e_latency_ms=per_case_ms,
                    hallucination=halluc,
                )
            )

        summary = aggregate_metrics(cases)
        gate_passed, gate_failures = evaluate_gates(summary, thresholds)
        report = EvalRunReport(
            run_id=f"eval_{uuid.uuid4().hex[:12]}",
            suite_name="legal_benchmark",
            mode="legal",
            dataset_path="domains/legal/eval/adversarial_cases.yaml",
            thresholds=thresholds,
            gate_passed=gate_passed,
            gate_failures=gate_failures,
            summary=summary,
            cases=cases,
        )
        if save:
            self._save_and_record_trajectory(report)
        return report

    def _save_and_record_trajectory(self, report: EvalRunReport) -> None:
        self.store.save_run(report)
        try:
            from app.core.evaluation.trajectory import QualityTrajectoryStore

            QualityTrajectoryStore(db_path=self.store.db_path).record_quality_point(
                source="eval_run",
                suite_name=report.suite_name,
                run_id=report.run_id,
                metrics={
                    "task_completion_rate": report.summary.task_completion_rate,
                    "tool_first_pass_rate": report.summary.tool_first_pass_rate,
                    "hallucination_rate": report.summary.hallucination_rate,
                    "ttft_p50_ms": report.summary.ttft_p50_ms,
                    "e2e_avg_ms": report.summary.e2e_avg_ms,
                    "total_tokens": report.summary.total_tokens,
                    "cost_usd": report.summary.total_cost_usd,
                },
            )
        except Exception as exc:
            logger.debug(f"[EvaluationRunner] Trajectory record skipped: {exc}")

    async def _evaluate_single_case(
        self,
        idx: int,
        case: Dict[str, Any],
        *,
        suite_name: str,
        mode: str,
        predict_fn: Optional[Callable[[Dict[str, Any]], Any]],
        thresholds: EvalGateThresholds,
        cost_by_model: Dict[str, float],
    ) -> CaseEvalMetrics:
        case_id = str(case.get("case_id") or case.get("id") or f"{suite_name}_{idx:02d}")
        question = str(case.get("input") or case.get("prompt") or case.get("question") or "")
        suite_tag = str(case.get("suite") or suite_name)
        truth = _extract_ground_truth(case)

        with eval_telemetry_scope() as scope:
            pred = await _run_predictor(predict_fn, question, mode, case, truth)
            elapsed_ms = scope.elapsed_ms()

        for model_id, model_cost in scope.cost_by_model.items():
            cost_by_model[model_id] = round(cost_by_model.get(model_id, 0.0) + model_cost, 8)

        pred = dict(pred or {})
        pred.setdefault("routing_skip_count", scope.routing_skip_count)
        pred.setdefault("routing_fallback_count", scope.routing_fallback_count)
        pred.setdefault("routing_rule_hits", dict(scope.routing_rule_hits))
        pred.setdefault("cached_input_tokens", scope.cached_input_tokens)

        return score_case(
            case_id=case_id,
            suite=suite_tag,
            question=question,
            prediction=pred,
            ground_truth=truth,
            tool_traces=scope.tool_traces or None,
            ttft_ms=pred.get("ttft_ms", scope.ttft_ms),
            e2e_latency_ms=float(pred.get("e2e_latency_ms", elapsed_ms)),
            input_tokens=int(pred.get("input_tokens", scope.input_tokens)),
            output_tokens=int(pred.get("output_tokens", scope.output_tokens)),
            cost_usd=float(pred.get("cost_usd", scope.cost_usd)),
            models_used=pred.get("models_used", scope.models_used),
            pass_threshold=thresholds.min_task_completion_rate,
            amount_tolerance=self.amount_tolerance,
        )

    async def arun_suite(
        self,
        dataset_path_or_suite: str,
        *,
        mode: str = "local",
        thresholds: Optional[EvalGateThresholds] = None,
        predict_fn: Optional[Callable[[Dict[str, Any]], Any]] = None,
        limit: Optional[int] = None,
        save: bool = True,
        progress_cb: Optional[Callable[[int, int], None]] = None,
    ) -> EvalRunReport:
        """Execute a full 5-dimensional evaluation suite asynchronously."""
        eff_thresholds = thresholds or EvalGateThresholds()
        if mode == "legal" or dataset_path_or_suite == "legal_benchmark":
            return await asyncio.to_thread(self._run_legal_suite, eff_thresholds, save)

        raw_cases, suite_name = _load_cases(dataset_path_or_suite)
        if limit is not None and limit > 0:
            raw_cases = raw_cases[: int(limit)]

        evaluated_cases: List[CaseEvalMetrics] = []
        cost_by_model: Dict[str, float] = {}
        total_cnt = len(raw_cases)

        for idx, case in enumerate(raw_cases, start=1):
            metrics = await self._evaluate_single_case(
                idx,
                case,
                suite_name=suite_name,
                mode=mode,
                predict_fn=predict_fn,
                thresholds=eff_thresholds,
                cost_by_model=cost_by_model,
            )
            evaluated_cases.append(metrics)
            if progress_cb is not None:
                progress_cb(idx, total_cnt)

        summary = aggregate_metrics(evaluated_cases, cost_by_model=cost_by_model)
        gate_passed, gate_failures = evaluate_gates(summary, eff_thresholds)
        report = EvalRunReport(
            run_id=f"eval_{uuid.uuid4().hex[:12]}",
            suite_name=suite_name,
            mode="live" if mode == "live" else "local",
            dataset_path=dataset_path_or_suite,
            thresholds=eff_thresholds,
            gate_passed=gate_passed,
            gate_failures=gate_failures,
            summary=summary,
            cases=evaluated_cases,
        )
        if save:
            self._save_and_record_trajectory(report)
        return report

    def run_suite(
        self,
        dataset_path_or_suite: str,
        *,
        mode: str = "local",
        thresholds: Optional[EvalGateThresholds] = None,
        predict_fn: Optional[Callable[[Dict[str, Any]], Any]] = None,
        limit: Optional[int] = None,
        save: bool = True,
        progress_cb: Optional[Callable[[int, int], None]] = None,
    ) -> EvalRunReport:
        """Synchronous wrapper around `arun_suite` for CLI and non-async callers."""
        if mode == "legal" or dataset_path_or_suite == "legal_benchmark":
            return self._run_legal_suite(thresholds or EvalGateThresholds(), save=save)
        coro = self.arun_suite(
            dataset_path_or_suite,
            mode=mode,
            thresholds=thresholds,
            predict_fn=predict_fn,
            limit=limit,
            save=save,
            progress_cb=progress_cb,
        )
        try:
            asyncio.get_running_loop()
        except RuntimeError:
            return asyncio.run(coro)
        raise RuntimeError("Cannot call synchronous run_suite inside an active event loop; await arun_suite instead")

    def import_legacy_v6_baseline(
        self,
        v6_path: str = "scratch/v6_benchmark_result.json",
    ) -> Optional[EvalRunReport]:
        """Read-only idempotent import of scratch/v6_benchmark_result.json without altering source file."""
        if not os.path.exists(v6_path):
            return None
        with open(v6_path, "r", encoding="utf-8") as f:
            data = json.load(f)

        cases: List[CaseEvalMetrics] = []
        for item in data.get("cases", []):
            m = item.get("metrics") or {}
            det_cnt = m.get("det_count")
            gt_cnt = m.get("gt_count")
            passed = bool(item.get("passed"))
            num_bad = (not passed) and (det_cnt != gt_cnt)
            halluc = HallucinationBreakdown(
                numeric_mismatch=num_bad,
                is_hallucinated=num_bad,
                reasons=[f"det_count={det_cnt} != gt_count={gt_cnt}"] if num_bad else [],
            )
            cases.append(
                CaseEvalMetrics(
                    case_id=str(item.get("case_id") or "unknown"),
                    suite="v6_user_perspective",
                    question=str(item.get("tag") or ""),
                    passed=passed,
                    failure_reason=None if passed else f"det_count={det_cnt}, gt_count={gt_cnt}",
                    sql_valid=1.0 if passed else 0.0,
                    amount_match=1.0 if passed else 0.0,
                    count_match=1.0 if det_cnt == gt_cnt else 0.0,
                    e2e_latency_ms=round(float(item.get("duration") or 0.0) * 1000.0, 2),
                    hallucination=halluc,
                )
            )

        summary = aggregate_metrics(cases)
        thresholds = EvalGateThresholds(min_task_completion_rate=0.80, max_hallucination_rate=0.20)
        gate_passed, gate_failures = evaluate_gates(summary, thresholds)
        report = EvalRunReport(
            run_id="imported_v6_benchmark",
            suite_name="v6_benchmark_baseline",
            mode="imported",
            dataset_path=v6_path,
            created_at=utc_now_iso(),
            thresholds=thresholds,
            gate_passed=gate_passed,
            gate_failures=gate_failures,
            summary=summary,
            cases=cases,
        )
        self.store.save_run(report)
        return report

    @staticmethod
    def export_markdown_report(report: EvalRunReport) -> str:
        """Render a clean 5-dimensional Markdown scorecard for PRs and audit reviews."""
        s = report.summary
        fmt_pct = lambda v: f"{v:.2%}" if v is not None else "未采样"
        fmt_ms = lambda v: f"{v:.1f} ms" if v is not None else "未采样"

        lines = [
            f"# Argus Agent 5 维评测报告 ({report.suite_name})",
            "",
            f"- **Run ID**: `{report.run_id}`",
            f"- **评测模式**: `{report.mode}` | **数据集**: `{report.dataset_path}`",
            f"- **门禁状态**: {'PASS' if report.gate_passed else 'FAIL'}",
            "",
            "## 五维核心指标",
            "",
            "| 维度 | 指标值 | 说明 |",
            "| :--- | :--- | :--- |",
            f"| 任务完成率 | {s.task_completion_rate:.2%} ({s.passed_cases}/{s.total_cases}) | 门限 >= {report.thresholds.min_task_completion_rate:.0%} |",
            f"| 工具调用成功率 (首轮 / 终态) | {fmt_pct(s.tool_first_pass_rate)} / {fmt_pct(s.tool_final_success_rate)} | 工具调用总次数: {s.tool_calls_total} |",
            f"| 首 Token 耗时 (TTFT P50 / P95) | {fmt_ms(s.ttft_p50_ms)} / {fmt_ms(s.ttft_p95_ms)} | 有效样本: {s.ttft_sample_count}; E2E 均值: {s.e2e_avg_ms:.1f} ms |",
            f"| 幻觉比例 (总 / 数值 / 引文 / 误调工具) | {s.hallucination_rate:.2%} / {s.numeric_hallucination_rate:.2%} / {s.citation_hallucination_rate:.2%} / {s.tool_hallucination_rate:.2%} | 门限 <= {fmt_pct(report.thresholds.max_hallucination_rate)} |",
            f"| 调用成本 (均值 / 总计) | ${s.avg_cost_usd_per_case:.6f} / ${s.total_cost_usd:.6f} | 总 Token: {s.total_tokens:,} (均 {s.avg_tokens_per_case:.1f}/题) |",
            "",
        ]
        if report.gate_failures:
            lines.append("## 门禁未通过项")
            lines.extend([f"- {msg}" for msg in report.gate_failures])
            lines.append("")

        failed = [c for c in report.cases if not c.passed or c.hallucination.is_hallucinated]
        if failed:
            lines.append("## 异常与幻觉用例明细")
            for c in failed:
                lines.append(
                    f"- `{c.case_id}`: passed={c.passed}, reason={c.failure_reason or '无'}, "
                    f"hallucination={c.hallucination.reasons}"
                )
        return "\n".join(lines)
