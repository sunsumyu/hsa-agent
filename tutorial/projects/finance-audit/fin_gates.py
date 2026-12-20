"""基于通用 Argus 底座 ``cores/base.py`` 的财务与审计规则引擎与符号门禁。

严格单向依赖原则：
- 仅导入通用底座 ``cores.base``。
- 零修改 ``cores/`` 或 ``app/``，零导入 ``domains/hsa`` 或 ``domains/legal``。
"""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Any, Dict, List, Optional

HERE = Path(__file__).resolve().parent
REPO_ROOT = HERE.parent.parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from cores.base import (  # noqa: E402
    BaseRuleEngine,
    BaseSymbolicGate,
    GateResult,
    RuleExecutionResult,
    RuleSpec,
)

DEFAULT_FIN_RULES_PATH = HERE / "config" / "fin_rules.yaml"


class FinanceRuleEngine(BaseRuleEngine):
    """YAML 驱动的财务与审计规则引擎，自动追踪 SHA-256 ``config_hash``。"""

    def __init__(self, config_path: Optional[Path | str] = None) -> None:
        super().__init__(config_path or DEFAULT_FIN_RULES_PATH)

    def evaluate_rule(self, rule: RuleSpec, context: Dict[str, Any]) -> RuleExecutionResult:
        rid = rule.rule_id
        params = rule.params

        if rid == "R-FIN-001":
            if "row" not in context:
                return RuleExecutionResult(rule_id=rid, matched=False, passed=True)
            row = context["row"] or {}
            expected = str(params.get("expected_title") or "示例科技有限公司")
            title = str(row.get("title") or "").strip()
            if title and title != expected:
                return RuleExecutionResult(
                    rule_id=rid,
                    matched=True,
                    passed=False,
                    reason=f"发票抬头不符：期望「{expected}」，实际「{title}」",
                    details={"error_code": "TITLE_MISMATCH", "need_human": False},
                )
            return RuleExecutionResult(rule_id=rid, matched=False, passed=True)

        if rid == "R-FIN-002":
            if "row" not in context:
                return RuleExecutionResult(rule_id=rid, matched=False, passed=True)
            row = context["row"] or {}
            cats = {str(c).lower() for c in (params.get("categories_requiring_approval") or ["travel", "差旅"])}
            cat = str(row.get("category") or "").strip().lower()
            ref = str(row.get("approval_ref") or "").strip()
            if cat in cats and not ref:
                return RuleExecutionResult(
                    rule_id=rid,
                    matched=True,
                    passed=False,
                    reason=f"发票 {row.get('invoice_id')} 属差旅费用但缺少出差审批单号",
                    details={"error_code": "MISSING_TRAVEL_APPROVAL", "need_human": True},
                )
            return RuleExecutionResult(rule_id=rid, matched=False, passed=True)

        if rid == "R-FIN-003":
            if "row" not in context:
                return RuleExecutionResult(rule_id=rid, matched=False, passed=True)
            row = context["row"] or {}
            limit = int(params.get("single_limit_cents", 500_000))
            cents = int(row.get("cents") or 0)
            if cents > limit:
                return RuleExecutionResult(
                    rule_id=rid,
                    matched=True,
                    passed=False,
                    reason=f"发票 {row.get('invoice_id')} 金额 {cents / 100:.2f} 元超过单笔 {limit / 100:.0f} 元复核阈值",
                    details={"error_code": "EXCEEDS_SINGLE_LIMIT", "need_human": True},
                )
            return RuleExecutionResult(rule_id=rid, matched=False, passed=True)

        if rid == "R-FIN-004":
            if "candidate_reply" not in context:
                return RuleExecutionResult(rule_id=rid, matched=False, passed=True)
            text = str(context.get("candidate_reply") or "")
            phrases: List[str] = list(params.get("blocked_phrases") or [])
            hits = [p for p in phrases if p and p in text]
            if hits:
                return RuleExecutionResult(
                    rule_id=rid,
                    matched=True,
                    passed=False,
                    reason=f"命中违规财务承诺表述: {', '.join(hits)}",
                    details={
                        "hits": hits,
                        "fallback_reply": str(params.get("fallback_reply") or ""),
                        "error_code": "UNSAFE_FIN_CLAIM",
                    },
                )
            return RuleExecutionResult(rule_id=rid, matched=False, passed=True)

        return RuleExecutionResult(rule_id=rid, matched=False, passed=True)


class ExpenseRowSymbolicGate(BaseSymbolicGate):
    """继承 Argus ``BaseSymbolicGate`` 的单条报销明细符号门禁。"""

    def __init__(self, engine: Optional[FinanceRuleEngine] = None) -> None:
        self.engine = engine or FinanceRuleEngine()

    def evaluate(self, state: Dict[str, Any]) -> GateResult:
        for rule_id in ("R-FIN-001", "R-FIN-002", "R-FIN-003"):
            spec = next((r for r in self.engine.list_rules() if r.rule_id == rule_id), None)
            if spec is None:
                continue
            res = self.engine.evaluate_rule(spec, state)
            if not res.passed:
                return GateResult(
                    passed=False,
                    reason=res.reason,
                    error_code=str(res.details.get("error_code") or rule_id),
                    details={
                        "rule_id": rule_id,
                        "need_human": bool(res.details.get("need_human", False)),
                        "config_hash": self.engine.config_hash,
                    },
                )
        return GateResult(passed=True, reason="报销明细合规", details={"config_hash": self.engine.config_hash})


class FinClaimGate(BaseSymbolicGate):
    """继承 Argus ``BaseSymbolicGate`` 的出站财务合规话术门禁。"""

    def __init__(self, engine: Optional[FinanceRuleEngine] = None) -> None:
        self.engine = engine or FinanceRuleEngine()

    def evaluate(self, state: Dict[str, Any]) -> GateResult:
        spec = next((r for r in self.engine.list_rules() if r.rule_id == "R-FIN-004"), None)
        if spec is None:
            return GateResult(passed=True, details={"config_hash": self.engine.config_hash})
        res = self.engine.evaluate_rule(spec, state)
        if not res.passed:
            return GateResult(
                passed=False,
                reason=res.reason,
                error_code=str(res.details.get("error_code") or "UNSAFE_FIN_CLAIM"),
                details={
                    "hits": list(res.details.get("hits") or []),
                    "fallback_reply": str(res.details.get("fallback_reply") or ""),
                    "config_hash": self.engine.config_hash,
                },
            )
        return GateResult(passed=True, details={"config_hash": self.engine.config_hash})
