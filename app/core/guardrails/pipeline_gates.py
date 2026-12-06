"""
app/core/guardrails/pipeline_gates.py
=====================================
Cohesive Deep Module for the 3-stage execution pipeline guardrails:
  - ``GuardrailResult``: Unified typed + dict-compatible gate contract
  - ``DiagnosticInterpreter``: Remediation hint decoder for Gate 1/2/3
  - ``guard_intent_alignment`` (Gate 1): Intent & methodology alignment
  - ``guard_sql_semantics`` (Gate 2): SQL archetype invariants & contradiction check
  - ``guard_result_matching`` (Gate 3): Execution result sanity check
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional

from loguru import logger

from app.core.guardrails.contradiction_detector import ContradictionDetector
from app.core.intent_validator import intent_validator
from app.core.query_classifier import query_classifier
from app.core.registry.archetype_registry import ArchetypeCategory, archetype_registry
from app.core.sql_evidence_resolver import resolve_user_query

_BASELINE_SQL_KEYWORDS = ("QUANTILE", "PERCENTILE", "AVG(", "MEDIAN(", "STDDEV(")
_SCALAR_AGG_FUNCTIONS = ("COUNT(", "COUNT (", "SUM(", "SUM (", "AVG(", "AVG (")
_SCHEMA_PROBE_PATTERN = re.compile(
    r"^\s*SELECT\s+(\*|[\w\s,]+)\s+FROM\s+\w+\s+LIMIT\s+[1-5]\s*;?\s*$",
    re.IGNORECASE,
)


@dataclass
class GuardrailResult:
    """统一门控审查与诊断标准化结果契约（兼容强类型属性与 dict 解构）。"""

    passed: bool
    error: Optional[str] = None
    warnings: List[str] = field(default_factory=list)
    diagnostic_hint: Optional[str] = None

    def __getitem__(self, item: str) -> Any:
        if item == "passed":
            return self.passed
        if item == "error":
            return self.error
        if item == "warnings":
            return self.warnings
        if item == "diagnostic_hint":
            return self.diagnostic_hint
        raise KeyError(item)

    def get(self, item: str, default: Any = None) -> Any:
        try:
            val = self[item]
            return val if val is not None else default
        except KeyError:
            return default

    def __bool__(self) -> bool:
        return bool(self.passed)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "passed": self.passed,
            "error": self.error,
            "warnings": list(self.warnings),
            "diagnostic_hint": self.diagnostic_hint,
        }


class DiagnosticInterpreter:
    """统一门控诊断解释器：生成领域专家级修复建议与诊断提示。"""

    @staticmethod
    def interpret_gate1_intent(error: Optional[str], warnings: Optional[List[str]] = None) -> Optional[str]:
        """解释 Gate 1 意图与方法论对齐结果"""
        warnings = warnings or []
        if not error and not warnings:
            return None
        if error:
            if any(kw in error for kw in ["排名", "基线", "RANKING", "分位数"]):
                return "提问为排名类查询，方法论中出现分位数阈值过滤，请精简方法论为基于指标降序排列与 LIMIT 提取。"
            return f"请重新审视提问中的审计目标与方法论对齐关系：{error}"
        return None

    @staticmethod
    def interpret_gate2_sql(
        error: Optional[str],
        warnings: Optional[List[str]] = None,
        archetypes: Optional[List[Any]] = None,
    ) -> Optional[str]:
        """解释 Gate 2 SQL 语义与领域任务原型不变式结果"""
        warnings = warnings or []
        if error:
            if any(kw in error for kw in ["GROUP BY", "LIMIT", "采样", "对账", "盘点", "明细流水"]):
                return "对于全量分析、对账或字典盘点任务，严禁使用 LIMIT 抽样明细流水，请改用 GROUP BY 聚合计算指标。"
            if any(kw in error for kw in ["恒假", "互斥", "冲突"]):
                return "检测到 SQL 在同一作用域内存在矛盾互斥谓词（如相同字段的多重不等式或排除全集），导致结果必然为空，请修正查询过滤条件。"
            return f"SQL 语义审查未通过：{error}，请根据审计业务逻辑调整 SQL 结构。"

        if warnings:
            for w in warnings:
                if any(kw in w for kw in ["RANKING", "基线", "quantile", "avg"]):
                    return "当前排名查询包含基线计算步骤，若无需相对基线偏离，请直接使用 ORDER BY 与 LIMIT。"
            return "; ".join(warnings)

        return None

    @staticmethod
    def interpret_gate3_result(error: Optional[str], warnings: Optional[List[str]] = None) -> Optional[str]:
        """解释 Gate 3 执行结果匹配情况"""
        warnings = warnings or []
        if error:
            return f"查询执行结果与预期严重不符：{error}，请检查字段投影与聚合口径。"
        if warnings:
            for w in warnings:
                if "None" in w or "执行失败" in w:
                    return "物理查询未返回有效结果（为 None），请检查底层数据库连接状态或前置 SQL 执行报错。"
            return "; ".join(warnings)
        return None


def guard_intent_alignment(state: Dict[str, Any]) -> GuardrailResult:
    """Gate 1: 意图与方法论的一致性校验守卫。"""
    try:
        original_question = state.get("original_question", "")
        methodology = state.get("methodology", "")

        if not original_question or not methodology:
            return GuardrailResult(passed=True, error=None, warnings=[], diagnostic_hint=None)

        query_type = query_classifier.classify(original_question)
        threshold_decision = state.get("threshold_decision", {})

        result = intent_validator.validate_alignment(
            original_query=original_question,
            query_type=query_type,
            methodology=methodology,
            threshold_decision=threshold_decision,
        )

        passed = result.get("passed", True)
        errors = result.get("errors", [])
        error_msg = "; ".join(errors) if errors else None

        if not passed:
            logger.warning(f"[Gate 1] Intent validation failed: {error_msg}")

        hint = DiagnosticInterpreter.interpret_gate1_intent(error_msg, [])
        return GuardrailResult(passed=passed, error=error_msg, warnings=[], diagnostic_hint=hint)

    except Exception as exc:
        logger.warning(f"[Gate 1] Intent validation error (defaulting to pass): {exc}")
        return GuardrailResult(passed=True, error=None, warnings=[], diagnostic_hint=None)


def _extract_guard_question(state: Any) -> str:
    """安全提取规范化后的用户原始审计问题。"""
    try:
        return (
            resolve_user_query(
                state=state if isinstance(state, dict) else None,
                fallback_keys=["user_input", "original_question", "user_query", "question"],
            )
            or ""
        )
    except Exception as exc:
        logger.debug(f"[Gate 2] Resolve user query skipped: {exc}")
        return ""


def _check_ranking_baseline_warning(
    sql_upper: str,
    question_lower: str,
    matched_archetypes: List[Any],
) -> Optional[GuardrailResult]:
    """检测排名类问题是否意外引入全局基线统计，返回非阻断告警结果。"""
    is_ranking_query = any(arch.category == ArchetypeCategory.RANKING for arch in matched_archetypes)
    if not is_ranking_query:
        is_ranking_query = any(kw in question_lower for kw in ["排名", "最高", "前", "top"])
    has_baseline = any(kw in sql_upper for kw in _BASELINE_SQL_KEYWORDS)
    if not (is_ranking_query and has_baseline and "OVER" not in sql_upper and "GROUP BY" not in sql_upper):
        return None

    warning = "RANKING查询包含基线计算步骤(quantile/avg)，可能产生语义偏离"
    logger.warning(f"[Gate 2] {warning}")
    hint = DiagnosticInterpreter.interpret_gate2_sql(None, [warning], matched_archetypes)
    return GuardrailResult(passed=True, error=None, warnings=[warning], diagnostic_hint=hint)


def _check_archetype_raw_limit(
    sql: str,
    sql_upper: str,
    matched_archetypes: List[Any],
    warnings: List[str],
) -> Optional[GuardrailResult]:
    """校验全量统计原型是否违规对明细流水施加 LIMIT 采样。"""
    has_group_by = "GROUP BY" in sql_upper
    has_limit = "LIMIT " in sql_upper or "LIMIT\n" in sql_upper or "LIMIT\t" in sql_upper
    is_scalar_agg = any(fn in sql_upper for fn in _SCALAR_AGG_FUNCTIONS)
    is_pure_schema_probe = bool(_SCHEMA_PROBE_PATTERN.match(sql)) and "WHERE" not in sql_upper

    for arch in matched_archetypes:
        if arch.forbid_raw_limit and has_limit and not has_group_by and not is_scalar_agg and not is_pure_schema_probe:
            err_msg = arch.enforcement_hint or f"本任务为【{arch.display_name}】任务，必须使用 GROUP BY 进行全量统计，严禁对明细流水施加 LIMIT 采样！"
            hint = DiagnosticInterpreter.interpret_gate2_sql(err_msg, warnings, matched_archetypes)
            return GuardrailResult(passed=False, error=err_msg, warnings=warnings, diagnostic_hint=hint)
    return None


def guard_sql_semantics(state: Any, sql: str) -> GuardrailResult:
    """Gate 2: SQL 语义与领域任务原型不变式守卫。"""
    if not sql:
        hint = DiagnosticInterpreter.interpret_gate2_sql("SQL为空", [])
        return GuardrailResult(passed=False, error="SQL为空", warnings=[], diagnostic_hint=hint)

    warnings: List[str] = []
    sql_upper = sql.upper().strip()
    question_lower = _extract_guard_question(state).lower()
    matched_archetypes = archetype_registry.match_archetypes(question_lower)

    ranking_result = _check_ranking_baseline_warning(sql_upper, question_lower, matched_archetypes)
    if ranking_result is not None:
        return ranking_result

    limit_result = _check_archetype_raw_limit(sql, sql_upper, matched_archetypes, warnings)
    if limit_result is not None:
        return limit_result

    violation = ContradictionDetector.detect(sql, archetypes=matched_archetypes)
    if violation:
        err_msg = f"【静态语义恒假拦截】{violation.message} 冲突谓词: {violation.conflicting_predicates}"
        logger.warning(f"[Gate 2 Contradiction] {err_msg}")
        hint = DiagnosticInterpreter.interpret_gate2_sql(err_msg, warnings, matched_archetypes)
        return GuardrailResult(passed=False, error=err_msg, warnings=warnings, diagnostic_hint=hint)

    hint = DiagnosticInterpreter.interpret_gate2_sql(None, warnings, matched_archetypes) if warnings else None
    return GuardrailResult(passed=True, error=None, warnings=warnings, diagnostic_hint=hint)


def guard_result_matching(state: Any) -> GuardrailResult:
    """Gate 3: 结果匹配校验 — 检查查询结果是否与审计目标匹配。"""
    try:
        result_data = state.get("raw_data", state.get("query_result", None)) if isinstance(state, dict) else None
    except Exception:
        result_data = None

    warnings: List[str] = []

    if result_data is None:
        warning = "查询结果为None，可能SQL执行失败"
        warnings.append(warning)
        hint = DiagnosticInterpreter.interpret_gate3_result(None, warnings)
        return GuardrailResult(passed=True, error=None, warnings=warnings, diagnostic_hint=hint)

    if isinstance(result_data, (list, tuple)) and len(result_data) == 0:
        logger.info("[Gate 3] 查询结果为空列表 — 可能确实无违规数据")
        return GuardrailResult(passed=True, error=None, warnings=warnings, diagnostic_hint=None)

    return GuardrailResult(passed=True, error=None, warnings=warnings, diagnostic_hint=None)
