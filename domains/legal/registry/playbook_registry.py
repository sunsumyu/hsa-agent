"""
domains/legal/registry/playbook_registry.py
=============================================
机构级审校标准 (Institutional Playbook) 与经验防投毒准入网关：
1. 从 domains/legal/registry/playbooks/ 加载企业合规与审校标准规则；
2. 实施经验防投毒门禁 (Anti-Poisoning Admission Gate)：严禁录入语法损坏的正则、
   空触发条件、缺少法条依据或自身建议违背法定底线（如建议超4倍LPR/押金概不退还）的规则；
3. 与红线导出器、ContractReviewer 协同，将机构风控口径注入审查与 .docx Redline 修订。
"""

from __future__ import annotations

import os
import re
from typing import Any, Dict, List, Literal, Optional, Tuple

import yaml
from pydantic import BaseModel, Field

from domains.legal.agents.fact_extractor import extract_case_metrics
from domains.legal.gates.usury_evaluator import UsuryEvaluator

_POISONED_CLAUSE_PATTERNS = ("一概不退", "概不退还", "概不负责", "随时单方免责", "放弃一切诉权")


class PlaybookRule(BaseModel):
    """单条机构合规审查 Playbook 规则。"""

    rule_id: str
    name: str
    risk_level: Literal["高危", "中危", "优化"] = "中危"
    trigger_keywords: List[str] = Field(default_factory=list)
    trigger_regex: Optional[str] = None
    statute_basis: str
    fallback_clause: str
    comment: str = ""
    enabled: bool = True


def validate_playbook_rule(rule: PlaybookRule) -> Tuple[bool, Optional[str]]:
    """经验防投毒门禁：在 Playbook 规则入库前校验正则有效性、法条完备性与替代条款合法性。"""
    if not (rule.rule_id or "").strip() or not (rule.name or "").strip():
        return False, "规则 ID 与名称不能为空"
    if not (rule.statute_basis or "").strip():
        return False, "缺少法定依据 (statute_basis)，拒绝入库"
    if not (rule.fallback_clause or "").strip():
        return False, "缺少合规替代条款 (fallback_clause)，拒绝入库"
    if not rule.trigger_keywords and not (rule.trigger_regex or "").strip():
        return False, "触发关键词与触发正则不能同时为空"

    if rule.trigger_regex:
        try:
            re.compile(rule.trigger_regex)
        except re.error as exc:
            return False, f"触发正则表达式语法非法: {exc}"

    # 检查推荐的替代条款本身是否违规（防错误经验自我强化投毒）
    if any(pat in rule.fallback_clause for pat in _POISONED_CLAUSE_PATTERNS):
        return False, "经验防投毒拦截：替代条款包含显著违法/霸王免责表述"

    metrics = extract_case_metrics(rule.fallback_clause)
    ann_pct = metrics.get("annual_interest_rate_pct")
    if ann_pct is None:
        m = re.search(r"年(?:利(?:率)?)?[:：\s为按]*(\d+(?:\.\d+)?)%", rule.fallback_clause)
        if m:
            ann_pct = float(m.group(1))
    if ann_pct is not None:
        fee_pct = float(metrics.get("disguised_fee_rate_pct") or 0.0)
        usury_res = UsuryEvaluator().evaluate(
            float(ann_pct) / 100.0,
            lpr_benchmark=None,
            disguised_fees_rate=fee_pct / 100.0,
        )
        if usury_res.is_usurious:
            return False, f"经验防投毒拦截：替代条款约定利率 ({ann_pct}%) 突破 4 倍 LPR 法定红线"

    return True, None


class PlaybookRegistry:
    """机构级合同与业务审校标准注册中心。"""

    def __init__(self, directory: Optional[str] = None) -> None:
        self.directory = directory or os.path.join(os.path.dirname(__file__), "playbooks")
        self._rules: Dict[str, PlaybookRule] = {}
        self._load_all()

    def _load_all(self) -> None:
        if not os.path.exists(self.directory):
            return
        for fname in sorted(os.listdir(self.directory)):
            if not (fname.endswith(".yaml") or fname.endswith(".yml")):
                continue
            path = os.path.join(self.directory, fname)
            with open(path, "r", encoding="utf-8") as f:
                items = yaml.safe_load(f) or []
            if not isinstance(items, list):
                continue
            for raw in items:
                if not isinstance(raw, dict):
                    continue
                rule = PlaybookRule(**raw)
                ok, _ = validate_playbook_rule(rule)
                if ok:
                    self._rules[rule.rule_id] = rule

    def list_rules(self, *, enabled_only: bool = False) -> List[PlaybookRule]:
        rules = list(self._rules.values())
        return [r for r in rules if r.enabled] if enabled_only else rules

    def add_rule(self, rule: PlaybookRule) -> PlaybookRule:
        ok, reason = validate_playbook_rule(rule)
        if not ok:
            raise ValueError(reason or "Playbook 规则未通过防投毒校验")
        self._rules[rule.rule_id] = rule
        return rule

    def remove_rule(self, rule_id: str) -> bool:
        return self._rules.pop(rule_id, None) is not None

    def evaluate_contract(self, contract_text: str) -> List[Dict[str, Any]]:
        """将启用中的 Playbook 规则匹配至合同正文，返回可转为 RedlineEdit 的命中共识。"""
        raw = (contract_text or "").strip()
        if not raw:
            return []

        lines = [ln.strip() for ln in raw.splitlines() if ln.strip()]
        hits: List[Dict[str, Any]] = []
        for rule in self.list_rules(enabled_only=True):
            matched_line = self._match_rule(raw, lines, rule)
            if matched_line is None:
                continue
            hits.append(
                {
                    "rule_id": rule.rule_id,
                    "clause_ref": f"[Playbook] {rule.name}",
                    "risk_level": rule.risk_level,
                    "original_text": matched_line,
                    "suggested_text": rule.fallback_clause,
                    "comment": rule.comment or rule.name,
                    "statute_basis": rule.statute_basis,
                }
            )
        return hits

    @staticmethod
    def _match_rule(raw: str, lines: List[str], rule: PlaybookRule) -> Optional[str]:
        if rule.trigger_regex:
            m = re.search(rule.trigger_regex, raw)
            if m:
                for ln in lines:
                    if re.search(rule.trigger_regex, ln):
                        return ln
                return m.group(0)
        for kw in rule.trigger_keywords:
            if kw in raw:
                for ln in lines:
                    if kw in ln:
                        return ln
                return kw
        return None


playbook_registry = PlaybookRegistry()
