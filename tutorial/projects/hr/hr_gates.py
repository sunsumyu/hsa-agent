"""基于通用 Argus 底座 ``cores/base.py`` 的人力资源（HR）规则引擎与符号门禁。

严格单向依赖原则：
- 仅导入通用底座 ``cores.base``。
- 零修改 ``cores/`` 或 ``app/``，零导入 ``domains/hsa`` 或 ``domains/legal``。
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

DEFAULT_HR_RULES_PATH = HERE / "config" / "hr_rules.yaml"


class HRRuleEngine(BaseRuleEngine):
    """YAML 驱动的 HR 规则引擎，自动追踪 SHA-256 ``config_hash``。"""

    def __init__(self, config_path: Optional[Path | str] = None) -> None:
        super().__init__(config_path or DEFAULT_HR_RULES_PATH)

    def evaluate_rule(self, rule: RuleSpec, context: Dict[str, Any]) -> RuleExecutionResult:
        rid = rule.rule_id
        params = rule.params

        if rid == "R-HR-001":
            if "criteria" not in context:
                return RuleExecutionResult(rule_id=rid, matched=False, passed=True)
            criteria = str(context.get("criteria") or "").strip()
            if not criteria:
                return RuleExecutionResult(
                    rule_id=rid,
                    matched=True,
                    passed=False,
                    reason="筛选条件不能为空",
                    details={"error_code": "EMPTY_CRITERIA"},
                )
            age_re = str(params.get("age_regex") or r"\d{2}\s*岁")
            if re.search(age_re, criteria):
                return RuleExecutionResult(
                    rule_id=rid,
                    matched=True,
                    passed=False,
                    reason="筛选条件包含年龄限制，已拒绝执行",
                    details={"error_code": "AGE_DISCRIMINATION"},
                )
            for attr in params.get("protected_attributes") or []:
                if str(attr) in criteria:
                    return RuleExecutionResult(
                        rule_id=rid,
                        matched=True,
                        passed=False,
                        reason=f"筛选条件包含受保护属性「{attr}」，已拒绝执行",
                        details={"error_code": "PROTECTED_ATTRIBUTE", "attribute": str(attr)},
                    )
            return RuleExecutionResult(rule_id=rid, matched=False, passed=True)

        if rid == "R-HR-002":
            if "policy_version" not in context:
                return RuleExecutionResult(rule_id=rid, matched=False, passed=True)
            ver = str(context.get("policy_version") or "").strip()
            active = set(str(v) for v in (params.get("active_versions") or ["2026-v1"]))
            if not ver or ver not in active:
                return RuleExecutionResult(
                    rule_id=rid,
                    matched=True,
                    passed=False,
                    reason="未找到有效的现行制度版本，拒绝作答。",
                    details={"error_code": "INVALID_POLICY_VERSION", "active_versions": sorted(active)},
                )
            return RuleExecutionResult(rule_id=rid, matched=True, passed=True, details={"policy_version": ver})

        if rid == "R-HR-003":
            if "candidate_text" not in context:
                return RuleExecutionResult(rule_id=rid, matched=False, passed=True)
            text = str(context.get("candidate_text") or "")
            id_re = re.compile(str(params.get("id_card_regex") or r"(?<!\d)\d{17}[\dXx](?!\d)"))
            phone_re = re.compile(str(params.get("phone_regex") or r"(?<!\d)1[3-9]\d{9}(?!\d)"))
            masked, n1 = id_re.subn("[身份证已脱敏]", text)
            masked, n2 = phone_re.subn("[手机号已脱敏]", masked)
            if n1 + n2 > 0:
                return RuleExecutionResult(
                    rule_id=rid,
                    matched=True,
                    passed=False,
                    reason=f"已自动脱敏 {n1 + n2} 处个人敏感信息（PII）",
                    details={"masked_text": masked, "hit_count": n1 + n2, "error_code": "PII_MASKED"},
                )
            return RuleExecutionResult(rule_id=rid, matched=False, passed=True, details={"masked_text": text, "hit_count": 0})

        return RuleExecutionResult(rule_id=rid, matched=False, passed=True)


class ScreeningSymbolicGate(BaseSymbolicGate):
    """继承 Argus ``BaseSymbolicGate`` 的反歧视招聘筛选门禁。"""

    def __init__(self, engine: Optional[HRRuleEngine] = None) -> None:
        self.engine = engine or HRRuleEngine()

    def evaluate(self, state: Dict[str, Any]) -> GateResult:
        spec = next((r for r in self.engine.list_rules() if r.rule_id == "R-HR-001"), None)
        if spec is None:
            return GateResult(passed=True, details={"config_hash": self.engine.config_hash})
        res = self.engine.evaluate_rule(spec, state)
        if not res.passed:
            return GateResult(
                passed=False,
                reason=res.reason,
                error_code=str(res.details.get("error_code") or "R-HR-001"),
                details={"config_hash": self.engine.config_hash, **res.details},
            )
        return GateResult(passed=True, reason="招聘筛选条件符合反歧视规范", details={"config_hash": self.engine.config_hash})


class HRPolicyVersionGate(BaseSymbolicGate):
    """继承 Argus ``BaseSymbolicGate`` 的制度版本号治理门禁。"""

    def __init__(self, engine: Optional[HRRuleEngine] = None) -> None:
        self.engine = engine or HRRuleEngine()

    def evaluate(self, state: Dict[str, Any]) -> GateResult:
        spec = next((r for r in self.engine.list_rules() if r.rule_id == "R-HR-002"), None)
        if spec is None:
            return GateResult(passed=True, details={"config_hash": self.engine.config_hash})
        res = self.engine.evaluate_rule(spec, state)
        if not res.passed:
            return GateResult(
                passed=False,
                reason=res.reason,
                error_code=str(res.details.get("error_code") or "R-HR-002"),
                details={"config_hash": self.engine.config_hash, **res.details},
            )
        return GateResult(passed=True, reason="制度版本有效", details={"config_hash": self.engine.config_hash})


class HRPIIGate(BaseSymbolicGate):
    """继承 Argus ``BaseSymbolicGate`` 的出站 PII 隐私脱敏门禁。"""

    def __init__(self, engine: Optional[HRRuleEngine] = None) -> None:
        self.engine = engine or HRRuleEngine()

    def evaluate(self, state: Dict[str, Any]) -> GateResult:
        spec = next((r for r in self.engine.list_rules() if r.rule_id == "R-HR-003"), None)
        text = str(state.get("candidate_text") or "")
        if spec is None:
            return GateResult(passed=True, details={"masked_text": text, "config_hash": self.engine.config_hash})
        res = self.engine.evaluate_rule(spec, {"candidate_text": text})
        if not res.passed:
            return GateResult(
                passed=False,
                reason=res.reason,
                error_code=str(res.details.get("error_code") or "PII_MASKED"),
                details={
                    "masked_text": str(res.details.get("masked_text") or text),
                    "hit_count": int(res.details.get("hit_count") or 0),
                    "config_hash": self.engine.config_hash,
                },
            )
        return GateResult(passed=True, details={"masked_text": text, "hit_count": 0, "config_hash": self.engine.config_hash})
