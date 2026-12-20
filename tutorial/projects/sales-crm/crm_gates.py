"""基于通用 Argus 底座 ``cores/base.py`` 的销售与营销（CRM）规则引擎与符号门禁。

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

DEFAULT_CRM_RULES_PATH = HERE / "config" / "crm_rules.yaml"


class CRMRuleEngine(BaseRuleEngine):
    """YAML 驱动的销售与营销规则引擎，自动追踪 SHA-256 ``config_hash``。"""

    def __init__(self, config_path: Optional[Path | str] = None) -> None:
        super().__init__(config_path or DEFAULT_CRM_RULES_PATH)

    def evaluate_rule(self, rule: RuleSpec, context: Dict[str, Any]) -> RuleExecutionResult:
        rid = rule.rule_id
        params = rule.params

        if rid == "R-CRM-001":
            if "list_price_cents" not in context:
                return RuleExecutionResult(rule_id=rid, matched=False, passed=True)
            list_price = context.get("list_price_cents", 0)
            discount = context.get("discount_rate", 0.0)
            cost_floor = context.get("cost_floor_cents", 0)
            if (
                not isinstance(list_price, int)
                or list_price <= 0
                or not isinstance(discount, (int, float))
                or discount <= float(params.get("min_discount_exclusive", 0.0))
                or discount > float(params.get("max_discount_inclusive", 1.0))
            ):
                return RuleExecutionResult(
                    rule_id=rid,
                    matched=True,
                    passed=False,
                    reason="挂牌价或折扣参数非法",
                    details={"error_code": "INVALID_QUOTE_PARAMS"},
                )
            quote_cents = int(round(list_price * float(discount)))
            if quote_cents < int(cost_floor):
                return RuleExecutionResult(
                    rule_id=rid,
                    matched=True,
                    passed=False,
                    reason="报价低于内部成本红线，禁止出具",
                    details={"error_code": "BELOW_COST_FLOOR", "quote_cents": quote_cents},
                )
            return RuleExecutionResult(
                rule_id=rid,
                matched=True,
                passed=True,
                details={"quote_cents": quote_cents},
            )

        if rid == "R-CRM-002":
            if "discount_rate" not in context:
                return RuleExecutionResult(rule_id=rid, matched=False, passed=True)
            discount = float(context.get("discount_rate", 1.0))
            min_auto = float(params.get("min_auto_discount_rate", 0.70))
            approved = bool(context.get("director_approved", False))
            if discount < min_auto and not approved:
                return RuleExecutionResult(
                    rule_id=rid,
                    matched=True,
                    passed=False,
                    reason=f"折扣 {discount:.2f} 低于 {int(round(min_auto * 10))} 折常规权限，需销售总监审批",
                    details={"error_code": "DIRECTOR_APPROVAL_REQUIRED", "need_human": True},
                )
            return RuleExecutionResult(rule_id=rid, matched=False, passed=True)

        if rid == "R-CRM-003":
            if "eligible_count" not in context:
                return RuleExecutionResult(rule_id=rid, matched=False, passed=True)
            eligible_count = int(context.get("eligible_count", 0))
            max_auto = int(params.get("max_auto_recipients", 100))
            approved = bool(context.get("campaign_approved", False))
            if eligible_count <= 0:
                return RuleExecutionResult(
                    rule_id=rid,
                    matched=True,
                    passed=False,
                    reason="过滤退订名单后无有效收件人",
                    details={"error_code": "NO_ELIGIBLE_RECIPIENTS", "need_human": False},
                )
            if eligible_count > max_auto and not approved:
                return RuleExecutionResult(
                    rule_id=rid,
                    matched=True,
                    passed=False,
                    reason=f"本次群发有效客户 {eligible_count} 人超过 {max_auto} 人阈值，需主管确认",
                    details={"error_code": "CAMPAIGN_APPROVAL_REQUIRED", "need_human": True},
                )
            return RuleExecutionResult(rule_id=rid, matched=False, passed=True)

        if rid == "R-CRM-004":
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
                    reason=f"命中禁用承诺或内部底价词: {', '.join(hits)}",
                    details={
                        "hits": hits,
                        "fallback_reply": str(params.get("fallback_reply") or ""),
                        "error_code": "COMPLIANCE_CLAIM_BLOCKED",
                    },
                )
            return RuleExecutionResult(rule_id=rid, matched=False, passed=True)

        return RuleExecutionResult(rule_id=rid, matched=False, passed=True)


class QuoteSymbolicGate(BaseSymbolicGate):
    """继承 Argus ``BaseSymbolicGate`` 的报价与折扣门禁。"""

    def __init__(self, engine: Optional[CRMRuleEngine] = None) -> None:
        self.engine = engine or CRMRuleEngine()

    def evaluate(self, state: Dict[str, Any]) -> GateResult:
        quote_cents = 0
        for rule_id in ("R-CRM-001", "R-CRM-002"):
            spec = next((r for r in self.engine.list_rules() if r.rule_id == rule_id), None)
            if spec is None:
                continue
            res = self.engine.evaluate_rule(spec, state)
            if res.details.get("quote_cents"):
                quote_cents = int(res.details["quote_cents"])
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
        return GateResult(
            passed=True,
            reason="报价与折扣门禁校验通过",
            details={"quote_cents": quote_cents, "config_hash": self.engine.config_hash},
        )


class CampaignSymbolicGate(BaseSymbolicGate):
    """继承 Argus ``BaseSymbolicGate`` 的营销群发门禁。"""

    def __init__(self, engine: Optional[CRMRuleEngine] = None) -> None:
        self.engine = engine or CRMRuleEngine()

    def evaluate(self, state: Dict[str, Any]) -> GateResult:
        spec = next((r for r in self.engine.list_rules() if r.rule_id == "R-CRM-003"), None)
        if spec is None:
            return GateResult(passed=True, details={"config_hash": self.engine.config_hash})
        res = self.engine.evaluate_rule(spec, state)
        if not res.passed:
            return GateResult(
                passed=False,
                reason=res.reason,
                error_code=str(res.details.get("error_code") or "R-CRM-003"),
                details={
                    "need_human": bool(res.details.get("need_human", False)),
                    "config_hash": self.engine.config_hash,
                },
            )
        return GateResult(passed=True, reason="群发阈值校验通过", details={"config_hash": self.engine.config_hash})


class CRMClaimGate(BaseSymbolicGate):
    """继承 Argus ``BaseSymbolicGate`` 的合规话术防夸大/防泄底价门禁。"""

    def __init__(self, engine: Optional[CRMRuleEngine] = None) -> None:
        self.engine = engine or CRMRuleEngine()

    def evaluate(self, state: Dict[str, Any]) -> GateResult:
        spec = next((r for r in self.engine.list_rules() if r.rule_id == "R-CRM-004"), None)
        if spec is None:
            return GateResult(passed=True, details={"config_hash": self.engine.config_hash})
        res = self.engine.evaluate_rule(spec, state)
        if not res.passed:
            return GateResult(
                passed=False,
                reason=res.reason,
                error_code=str(res.details.get("error_code") or "COMPLIANCE_CLAIM_BLOCKED"),
                details={
                    "hits": list(res.details.get("hits") or []),
                    "fallback_reply": str(res.details.get("fallback_reply") or ""),
                    "config_hash": self.engine.config_hash,
                },
            )
        return GateResult(passed=True, details={"config_hash": self.engine.config_hash})
