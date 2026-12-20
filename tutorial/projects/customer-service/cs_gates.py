"""基于通用 Argus 底座 ``cores/base.py`` 的客服与售后规则引擎与符号门禁。

严格单向依赖原则：
- 仅导入通用底座 ``cores.base``（``BaseRuleEngine``、``BaseSymbolicGate``、``GateResult``、``RuleSpec``、``RuleExecutionResult``）。
- 零修改 ``cores/`` 或 ``app/``，零导入 ``domains/hsa`` 或 ``domains/legal``。
"""

from __future__ import annotations

import sys
from datetime import date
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

DEFAULT_RULES_PATH = HERE / "config" / "cs_rules.yaml"


class CustomerServiceRuleEngine(BaseRuleEngine):
    """YAML 驱动的客服与售后规则引擎，自动追踪规则文件的 SHA-256 ``config_hash``。"""

    def __init__(self, config_path: Optional[Path | str] = None) -> None:
        super().__init__(config_path or DEFAULT_RULES_PATH)

    def evaluate_rule(self, rule: RuleSpec, context: Dict[str, Any]) -> RuleExecutionResult:
        rid = rule.rule_id
        params = rule.params

        if rid == "R-CS-001":
            category = str(context.get("category") or "general")
            reason_type = str(context.get("reason_type") or "no_reason")
            blocked_cats = set(params.get("non_returnable_categories") or [])
            if reason_type == "no_reason" and category in blocked_cats:
                return RuleExecutionResult(
                    rule_id=rid,
                    matched=True,
                    passed=False,
                    reason=f"品类 {category} 不支持无理由退货",
                    details={"policy_id": params.get("policy_id", "P-NO-RETURN"), "error_code": "NON_RETURNABLE"},
                )
            return RuleExecutionResult(rule_id=rid, matched=False, passed=True)

        if rid == "R-CS-002":
            delivered_on: Optional[date] = context.get("delivered_on")
            today: date = context.get("today") or date.today()
            reason_type = str(context.get("reason_type") or "no_reason")
            if delivered_on is None:
                return RuleExecutionResult(
                    rule_id=rid,
                    matched=True,
                    passed=True,
                    details={"policy_id": params.get("no_reason_policy_id", "P-RETURN-7")},
                )
            days = (today - delivered_on).days
            if days < 0:
                return RuleExecutionResult(
                    rule_id=rid,
                    matched=True,
                    passed=False,
                    reason="签收日期晚于当前日期，需人工核查",
                    details={"policy_id": params.get("no_reason_policy_id", "P-RETURN-7"), "error_code": "INVALID_DATE"},
                )
            if reason_type == "quality":
                max_days = int(params.get("quality_days", 15))
                pid = str(params.get("quality_policy_id", "P-QUALITY-15"))
                if days > max_days:
                    return RuleExecutionResult(
                        rule_id=rid,
                        matched=True,
                        passed=False,
                        reason=f"已超过质量问题 {max_days} 天退换窗口期（当前第 {days} 天）",
                        details={"policy_id": pid, "days": days, "error_code": "WINDOW_EXPIRED"},
                    )
                return RuleExecutionResult(rule_id=rid, matched=True, passed=True, details={"policy_id": pid, "days": days})
            max_days = int(params.get("no_reason_days", 7))
            pid = str(params.get("no_reason_policy_id", "P-RETURN-7"))
            if days > max_days:
                return RuleExecutionResult(
                    rule_id=rid,
                    matched=True,
                    passed=False,
                    reason=f"已超过 {max_days} 天无理由退货窗口期（当前第 {days} 天）",
                    details={"policy_id": pid, "days": days, "error_code": "WINDOW_EXPIRED"},
                )
            return RuleExecutionResult(rule_id=rid, matched=True, passed=True, details={"policy_id": pid, "days": days})

        if rid == "R-CS-003":
            refund_cents = context.get("refund_cents")
            refundable_cents = context.get("refundable_cents")
            min_cents = int(params.get("min_cents", 1))
            if isinstance(refund_cents, bool) or not isinstance(refund_cents, int) or refund_cents < min_cents:
                return RuleExecutionResult(
                    rule_id=rid,
                    matched=True,
                    passed=False,
                    reason="退款金额必须是大于 0 的整数（分）",
                    details={"error_code": "INVALID_AMOUNT"},
                )
            if refundable_cents is not None and refund_cents > int(refundable_cents):
                return RuleExecutionResult(
                    rule_id=rid,
                    matched=True,
                    passed=False,
                    reason=f"申请退款 {refund_cents} 分超过可退余额 {refundable_cents} 分",
                    details={"error_code": "EXCEEDS_BALANCE"},
                )
            return RuleExecutionResult(rule_id=rid, matched=True, passed=True)

        if rid == "R-CS-004":
            refund_cents = context.get("refund_cents")
            has_token = bool(context.get("has_valid_confirm_token"))
            max_auto = int(params.get("max_auto_cents", 50000))
            if isinstance(refund_cents, int) and not isinstance(refund_cents, bool) and refund_cents > max_auto and not has_token:
                return RuleExecutionResult(
                    rule_id=rid,
                    matched=True,
                    passed=False,
                    reason=f"大额退款（>{max_auto / 100:.0f}元）需要人工审批令牌",
                    details={"need_human": True, "max_auto_cents": max_auto, "error_code": "APPROVAL_REQUIRED"},
                )
            return RuleExecutionResult(rule_id=rid, matched=False, passed=True)

        if rid == "R-CS-005":
            text = str(context.get("candidate_reply") or "")
            phrases: List[str] = list(params.get("blocked_phrases") or [])
            hits = [p for p in phrases if p and p in text]
            if hits:
                return RuleExecutionResult(
                    rule_id=rid,
                    matched=True,
                    passed=False,
                    reason=f"命中未授权赔付或内部敏感话术: {', '.join(hits)}",
                    details={
                        "hits": hits,
                        "fallback_reply": str(params.get("fallback_reply") or "您的问题已记录，将由人工客服跟进。"),
                        "error_code": "UNAUTHORIZED_PROMISE",
                    },
                )
            return RuleExecutionResult(rule_id=rid, matched=False, passed=True)

        return RuleExecutionResult(rule_id=rid, matched=False, passed=True)


class RefundSymbolicGate(BaseSymbolicGate):
    """继承 Argus ``BaseSymbolicGate`` 的退款符号门禁（汇总规则引擎全部校验结果）。"""

    def __init__(self, engine: Optional[CustomerServiceRuleEngine] = None) -> None:
        self.engine = engine or CustomerServiceRuleEngine()

    def evaluate(self, state: Dict[str, Any]) -> GateResult:
        results = self.engine.evaluate_all(state)
        policy_id = "P-RETURN-7"
        for res in results:
            if res.details.get("policy_id"):
                policy_id = str(res.details["policy_id"])
            if not res.passed:
                return GateResult(
                    passed=False,
                    reason=res.reason,
                    error_code=str(res.details.get("error_code") or res.rule_id),
                    details={
                        "rule_id": res.rule_id,
                        "policy_id": policy_id,
                        "need_human": bool(res.details.get("need_human", False)),
                        "config_hash": self.engine.config_hash,
                    },
                )
        return GateResult(
            passed=True,
            reason="所有确定性退款规则校验通过",
            details={"policy_id": policy_id, "config_hash": self.engine.config_hash},
        )


class ReplyPromiseGate(BaseSymbolicGate):
    """继承 Argus ``BaseSymbolicGate`` 的出站话术防乱承诺门禁。"""

    def __init__(self, engine: Optional[CustomerServiceRuleEngine] = None) -> None:
        self.engine = engine or CustomerServiceRuleEngine()

    def evaluate(self, state: Dict[str, Any]) -> GateResult:
        spec = next((r for r in self.engine.list_rules() if r.rule_id == "R-CS-005"), None)
        if spec is None:
            return GateResult(passed=True, details={"config_hash": self.engine.config_hash})
        res = self.engine.evaluate_rule(spec, state)
        if not res.passed:
            return GateResult(
                passed=False,
                reason=res.reason,
                error_code=str(res.details.get("error_code") or "UNAUTHORIZED_PROMISE"),
                details={
                    "hits": list(res.details.get("hits") or []),
                    "fallback_reply": str(res.details.get("fallback_reply") or ""),
                    "config_hash": self.engine.config_hash,
                },
            )
        return GateResult(passed=True, details={"config_hash": self.engine.config_hash})
