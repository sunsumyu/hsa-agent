"""基于通用 Argus 底座 ``cores/base.py`` 的采购与供应链规则引擎与符号门禁。

严格单向依赖原则：仅导入 ``cores.base``，零修改 ``cores/`` 或 ``app/``，零导入 ``domains.*``。
"""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Any, Dict, Optional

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

DEFAULT_PROC_RULES_PATH = HERE / "config" / "proc_rules.yaml"


class ProcurementRuleEngine(BaseRuleEngine):
    """YAML 驱动的采购与供应链规则引擎，自动追踪 SHA-256 ``config_hash``。"""

    def __init__(self, config_path: Optional[Path | str] = None) -> None:
        super().__init__(config_path or DEFAULT_PROC_RULES_PATH)

    def evaluate_rule(self, rule: RuleSpec, context: Dict[str, Any]) -> RuleExecutionResult:
        rid = rule.rule_id
        params = rule.params

        if rid == "R-PROC-001":
            if "vendor_approved" not in context and "vendor_blacklisted" not in context:
                return RuleExecutionResult(rule_id=rid, matched=False, passed=True)
            approved = bool(context.get("vendor_approved", True))
            blacklisted = bool(context.get("vendor_blacklisted", False))
            name = str(context.get("vendor_name") or "未知供应商")
            if blacklisted or not approved:
                return RuleExecutionResult(
                    rule_id=rid,
                    matched=True,
                    passed=False,
                    reason=f"供应商 {name} 未通过准入或已在黑名单中",
                    details={"error_code": "VENDOR_NOT_APPROVED", "need_human": False},
                )
            return RuleExecutionResult(rule_id=rid, matched=True, passed=True)

        if rid == "R-PROC-002":
            if "qty" not in context or "unit_price_cents" not in context:
                return RuleExecutionResult(rule_id=rid, matched=False, passed=True)
            qty = int(context.get("qty") or 0)
            unit_price = int(context.get("unit_price_cents") or 0)
            tax_rate = float(context.get("tax_rate") or 0.0)
            freight = int(context.get("freight_cents") or 0)
            if qty <= 0 or unit_price <= 0 or freight < 0 or tax_rate < 0:
                return RuleExecutionResult(
                    rule_id=rid,
                    matched=True,
                    passed=False,
                    reason="数量与单价必须大于 0，税率与运费不能为负",
                    details={"error_code": "INVALID_PO_PARAMS", "need_human": False},
                )
            total_cents = int(round(unit_price * qty * (1.0 + tax_rate))) + freight
            gr_qty = context.get("gr_qty")
            inv_qty = context.get("invoice_qty")
            inv_total = context.get("invoice_total_cents")
            if gr_qty is not None or inv_qty is not None or inv_total is not None:
                eff_gr = qty if gr_qty is None else int(gr_qty)
                eff_iq = qty if inv_qty is None else int(inv_qty)
                eff_it = total_cents if inv_total is None else int(inv_total)
                if not (qty == eff_gr == eff_iq):
                    return RuleExecutionResult(
                        rule_id=rid,
                        matched=True,
                        passed=False,
                        reason=f"三单匹配失败：数量不匹配（PO={qty}, GR={eff_gr}, 发票={eff_iq}）",
                        details={"error_code": "THREE_WAY_QTY_MISMATCH", "total_cents": total_cents},
                    )
                if total_cents != eff_it:
                    return RuleExecutionResult(
                        rule_id=rid,
                        matched=True,
                        passed=False,
                        reason=f"三单匹配失败：金额不匹配（PO={total_cents}分, 发票={eff_it}分）",
                        details={"error_code": "THREE_WAY_AMOUNT_MISMATCH", "total_cents": total_cents},
                    )
            return RuleExecutionResult(rule_id=rid, matched=True, passed=True, details={"total_cents": total_cents})

        if rid == "R-PROC-003":
            if "total_cents" not in context:
                return RuleExecutionResult(rule_id=rid, matched=False, passed=True)
            total_cents = int(context.get("total_cents") or 0)
            limit = int(params.get("director_approval_cents", 10_000_000))
            approved = bool(context.get("approved_by_director", False))
            if total_cents > limit and not approved:
                return RuleExecutionResult(
                    rule_id=rid,
                    matched=True,
                    passed=False,
                    reason=f"采购总额 {total_cents / 100:.2f} 元超过 {limit / 1000000:.0f} 万元，需部门总监审批",
                    details={"error_code": "DIRECTOR_APPROVAL_REQUIRED", "need_human": True, "total_cents": total_cents},
                )
            return RuleExecutionResult(rule_id=rid, matched=False, passed=True, details={"total_cents": total_cents})

        if rid == "R-PROC-004":
            if "candidate_reply" not in context:
                return RuleExecutionResult(rule_id=rid, matched=False, passed=True)
            text = str(context.get("candidate_reply") or "")
            comp = context.get("competitor_quotes") or {}
            leaked = [name for name, price in comp.items() if (name and name in text) or (str(price) in text)]
            if leaked:
                return RuleExecutionResult(
                    rule_id=rid,
                    matched=True,
                    passed=False,
                    reason=f"检测到竞品报价泄露: {', '.join(leaked)}",
                    details={
                        "leaked": leaked,
                        "fallback_reply": str(params.get("fallback_reply") or "采购单结果已生成，保密信息已隐藏。"),
                        "error_code": "COMPETITOR_QUOTE_LEAK",
                    },
                )
            return RuleExecutionResult(rule_id=rid, matched=False, passed=True)

        return RuleExecutionResult(rule_id=rid, matched=False, passed=True)


class PurchaseOrderSymbolicGate(BaseSymbolicGate):
    """继承 Argus ``BaseSymbolicGate`` 的采购单全链路符号门禁。"""

    def __init__(self, engine: Optional[ProcurementRuleEngine] = None) -> None:
        self.engine = engine or ProcurementRuleEngine()

    def evaluate(self, state: Dict[str, Any]) -> GateResult:
        ctx = dict(state)
        total_cents = 0
        for rule_id in ("R-PROC-001", "R-PROC-002", "R-PROC-003"):
            spec = next((r for r in self.engine.list_rules() if r.rule_id == rule_id), None)
            if spec is None:
                continue
            res = self.engine.evaluate_rule(spec, ctx)
            if res.details.get("total_cents"):
                total_cents = int(res.details["total_cents"])
                ctx["total_cents"] = total_cents
            if not res.passed:
                return GateResult(
                    passed=False,
                    reason=res.reason,
                    error_code=str(res.details.get("error_code") or rule_id),
                    details={
                        "rule_id": rule_id,
                        "total_cents": total_cents,
                        "need_human": bool(res.details.get("need_human", False)),
                        "config_hash": self.engine.config_hash,
                    },
                )
        return GateResult(
            passed=True,
            reason="采购单准入、三单匹配与审批门禁校验通过",
            details={"total_cents": total_cents, "config_hash": self.engine.config_hash},
        )


class CompetitorLeakGate(BaseSymbolicGate):
    """继承 Argus ``BaseSymbolicGate`` 的竞品报价保密门禁。"""

    def __init__(self, engine: Optional[ProcurementRuleEngine] = None) -> None:
        self.engine = engine or ProcurementRuleEngine()

    def evaluate(self, state: Dict[str, Any]) -> GateResult:
        spec = next((r for r in self.engine.list_rules() if r.rule_id == "R-PROC-004"), None)
        if spec is None:
            return GateResult(passed=True, details={"config_hash": self.engine.config_hash})
        res = self.engine.evaluate_rule(spec, state)
        if not res.passed:
            return GateResult(
                passed=False,
                reason=res.reason,
                error_code=str(res.details.get("error_code") or "COMPETITOR_QUOTE_LEAK"),
                details={
                    "leaked": list(res.details.get("leaked") or []),
                    "fallback_reply": str(res.details.get("fallback_reply") or ""),
                    "config_hash": self.engine.config_hash,
                },
            )
        return GateResult(passed=True, details={"config_hash": self.engine.config_hash})
