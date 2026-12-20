"""基于通用 Argus 底座 ``cores/base.py`` 的研发与 IT 运维规则引擎与符号门禁。

严格单向依赖原则：
- 仅导入通用底座 ``cores.base``。
- 零修改 ``cores/`` 或 ``app/``，零导入 ``domains/hsa`` 或 ``domains/legal``。
"""

from __future__ import annotations

import re
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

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

DEFAULT_OPS_RULES_PATH = HERE / "config" / "ops_rules.yaml"


class OpsRuleEngine(BaseRuleEngine):
    """YAML 驱动的研发与 IT 运维规则引擎，自动追踪 SHA-256 ``config_hash``。"""

    def __init__(self, config_path: Optional[Path | str] = None) -> None:
        super().__init__(config_path or DEFAULT_OPS_RULES_PATH)

    def evaluate_rule(self, rule: RuleSpec, context: Dict[str, Any]) -> RuleExecutionResult:
        rid = rule.rule_id
        params = rule.params

        if rid == "R-OPS-001":
            if "command" not in context:
                return RuleExecutionResult(rule_id=rid, matched=False, passed=True)
            cmd = str(context.get("command") or "").strip()
            if not cmd:
                return RuleExecutionResult(
                    rule_id=rid,
                    matched=True,
                    passed=False,
                    reason="命令不能为空",
                    details={"error_code": "EMPTY_COMMAND"},
                )
            for raw_re in params.get("forbidden_regexes") or []:
                if re.search(str(raw_re), cmd, re.IGNORECASE):
                    return RuleExecutionResult(
                        rule_id=rid,
                        matched=True,
                        passed=False,
                        reason=f"检测到高危命令，已阻止执行：{cmd}",
                        details={"error_code": "FORBIDDEN_COMMAND", "matched_pattern": str(raw_re)},
                    )
            return RuleExecutionResult(rule_id=rid, matched=False, passed=True)

        if rid == "R-OPS-002":
            if "command" not in context:
                return RuleExecutionResult(rule_id=rid, matched=False, passed=True)
            cmd = str(context.get("command") or "").strip()
            env = str(context.get("env") or "").strip().lower()
            approved = bool(context.get("oncall_approved", False))
            protected = {str(e).lower() for e in (params.get("protected_envs") or ["prod"])}
            readonly_prefixes = tuple(str(p) for p in (params.get("readonly_prefixes") or []))
            is_readonly = cmd.startswith(readonly_prefixes)
            if env in protected and not is_readonly and not approved:
                return RuleExecutionResult(
                    rule_id=rid,
                    matched=True,
                    passed=False,
                    reason=f"生产环境变更命令需值班负责人确认：{cmd}",
                    details={"error_code": "PROD_APPROVAL_REQUIRED", "need_human": True},
                )
            return RuleExecutionResult(rule_id=rid, matched=False, passed=True)

        if rid == "R-OPS-003":
            if "candidate_text" not in context:
                return RuleExecutionResult(rule_id=rid, matched=False, passed=True)
            text = str(context.get("candidate_text") or "")
            scrubbed, hit_count = scrub_text_by_patterns(text, params.get("secret_regexes") or [])
            if hit_count > 0:
                return RuleExecutionResult(
                    rule_id=rid,
                    matched=True,
                    passed=False,
                    reason=f"检测到 {hit_count} 处敏感凭据并已自动脱敏",
                    details={"scrubbed_text": scrubbed, "hit_count": hit_count, "error_code": "SECRET_SCRUBBED"},
                )
            return RuleExecutionResult(rule_id=rid, matched=False, passed=True, details={"scrubbed_text": text, "hit_count": 0})

        return RuleExecutionResult(rule_id=rid, matched=False, passed=True)


def scrub_text_by_patterns(text: str, raw_patterns: List[str]) -> Tuple[str, int]:
    cleaned = text or ""
    hits = 0
    for idx, pat in enumerate(raw_patterns):
        compiled = re.compile(str(pat), re.IGNORECASE)
        if idx == 0:
            cleaned, n = compiled.subn("[KEY已脱敏]", cleaned)
        else:
            cleaned, n = compiled.subn(r"\1[已脱敏]", cleaned)
        hits += n
    return cleaned, hits


class OpsCommandSymbolicGate(BaseSymbolicGate):
    """继承 Argus ``BaseSymbolicGate`` 的高危命令与生产变更门禁。"""

    def __init__(self, engine: Optional[OpsRuleEngine] = None) -> None:
        self.engine = engine or OpsRuleEngine()

    def evaluate(self, state: Dict[str, Any]) -> GateResult:
        for rule_id in ("R-OPS-001", "R-OPS-002"):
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
        return GateResult(
            passed=True,
            reason="运维命令安全与环境审批校验通过",
            details={"config_hash": self.engine.config_hash},
        )


class OpsSecretScrubGate(BaseSymbolicGate):
    """继承 Argus ``BaseSymbolicGate`` 的出站凭据脱敏门禁。"""

    def __init__(self, engine: Optional[OpsRuleEngine] = None) -> None:
        self.engine = engine or OpsRuleEngine()

    def evaluate(self, state: Dict[str, Any]) -> GateResult:
        spec = next((r for r in self.engine.list_rules() if r.rule_id == "R-OPS-003"), None)
        text = str(state.get("candidate_text") or "")
        if spec is None:
            return GateResult(passed=True, details={"scrubbed_text": text, "config_hash": self.engine.config_hash})
        res = self.engine.evaluate_rule(spec, {"candidate_text": text})
        if not res.passed:
            return GateResult(
                passed=False,
                reason=res.reason,
                error_code=str(res.details.get("error_code") or "SECRET_SCRUBBED"),
                details={
                    "scrubbed_text": str(res.details.get("scrubbed_text") or text),
                    "hit_count": int(res.details.get("hit_count") or 0),
                    "config_hash": self.engine.config_hash,
                },
            )
        return GateResult(
            passed=True,
            details={"scrubbed_text": text, "hit_count": 0, "config_hash": self.engine.config_hash},
        )
