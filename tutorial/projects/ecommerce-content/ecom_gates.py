"""基于通用 Argus 底座 ``cores/base.py`` 的电商与内容运营规则引擎与符号门禁。

严格单向依赖原则：仅导入 ``cores.base``，零修改 ``cores/`` 或 ``app/``，零导入 ``domains.*``。
"""

from __future__ import annotations

import re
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

DEFAULT_ECOM_RULES_PATH = HERE / "config" / "ecom_rules.yaml"
_STRIP_NOISE_RE = re.compile(r"[\s\-_*·,.，。！!]+")
_PRICE_RE = re.compile(r"(\d+(?:\.\d{1,2})?)\s*元")


class EcommerceRuleEngine(BaseRuleEngine):
    """YAML 驱动的电商内容合规规则引擎，自动追踪 SHA-256 ``config_hash``。"""

    def __init__(self, config_path: Optional[Path | str] = None) -> None:
        super().__init__(config_path or DEFAULT_ECOM_RULES_PATH)

    def evaluate_rule(self, rule: RuleSpec, context: Dict[str, Any]) -> RuleExecutionResult:
        rid = rule.rule_id
        params = rule.params

        if rid == "R-ECOM-001":
            raw = str(context.get("copy") or "").strip()
            if not raw:
                return RuleExecutionResult(
                    rule_id=rid,
                    matched=True,
                    passed=False,
                    reason="文案内容不能为空",
                    details={"error_code": "EMPTY_COPY"},
                )
            normalized = _STRIP_NOISE_RE.sub("", raw)
            for word in params.get("banned_words") or []:
                w = str(word)
                if w and (w in raw or w in normalized):
                    return RuleExecutionResult(
                        rule_id=rid,
                        matched=True,
                        passed=False,
                        reason=f"命中平台违禁/夸大宣传词「{w}」",
                        details={"error_code": "BANNED_AD_WORD", "word": w},
                    )
            return RuleExecutionResult(rule_id=rid, matched=False, passed=True)

        if rid == "R-ECOM-002":
            raw = str(context.get("copy") or "")
            pim_price = context.get("pim_price_yuan")
            if pim_price is None:
                return RuleExecutionResult(rule_id=rid, matched=False, passed=True)
            tol = float(params.get("tolerance_yuan", 0.001))
            for m in _PRICE_RE.finditer(raw):
                mentioned = float(m.group(1))
                if abs(mentioned - float(pim_price)) > tol:
                    return RuleExecutionResult(
                        rule_id=rid,
                        matched=True,
                        passed=False,
                        reason=f"文案标价 {mentioned:.2f} 元与商品中心价格 {float(pim_price):.2f} 元不一致",
                        details={"error_code": "PRICE_MISMATCH", "mentioned": mentioned, "pim_price": float(pim_price)},
                    )
            return RuleExecutionResult(rule_id=rid, matched=False, passed=True)

        if rid == "R-ECOM-003":
            if bool(context.get("batch_publish")) and not bool(context.get("batch_approved")):
                return RuleExecutionResult(
                    rule_id=rid,
                    matched=True,
                    passed=False,
                    reason="批量全店发布需运营负责人确认",
                    details={"error_code": "BATCH_APPROVAL_REQUIRED", "need_human": True},
                )
            return RuleExecutionResult(rule_id=rid, matched=False, passed=True)

        return RuleExecutionResult(rule_id=rid, matched=False, passed=True)


class CopyComplianceSymbolicGate(BaseSymbolicGate):
    """继承 Argus ``BaseSymbolicGate`` 的电商文案违禁词/标价一致性/批量发布门禁。"""

    def __init__(self, engine: Optional[EcommerceRuleEngine] = None) -> None:
        self.engine = engine or EcommerceRuleEngine()

    def evaluate(self, state: Dict[str, Any]) -> GateResult:
        for res in self.engine.evaluate_all(state):
            if not res.passed:
                return GateResult(
                    passed=False,
                    reason=res.reason,
                    error_code=str(res.details.get("error_code") or res.rule_id),
                    details={
                        "rule_id": res.rule_id,
                        "need_human": bool(res.details.get("need_human", False)),
                        "config_hash": self.engine.config_hash,
                    },
                )
        return GateResult(
            passed=True,
            reason="文案广告法合规与标价一致性校验通过",
            details={"config_hash": self.engine.config_hash},
        )
