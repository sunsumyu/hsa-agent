"""
tests/unit/test_base_rule_engine.py
====================================
Unit tests for cores.base.BaseRuleEngine & RuleSpec config loading.
"""

from __future__ import annotations

from typing import Any, Dict

from cores.base import BaseRuleEngine, RuleExecutionResult, RuleSpec
from domains.hsa.skills.rules.audit_rules import AuditRuleEngine


class _KeywordRuleEngine(BaseRuleEngine):
    def evaluate_rule(self, rule: RuleSpec, context: Dict[str, Any]) -> RuleExecutionResult:
        kw = str(rule.params.get("keyword", ""))
        text = str(context.get("text", ""))
        matched = bool(kw and kw in text)
        return RuleExecutionResult(rule_id=rule.rule_id, matched=matched, passed=not matched)


def test_base_rule_engine_loads_yaml_and_tracks_hash(tmp_path):
    cfg = tmp_path / "rules.yaml"
    cfg.write_text(
        "rules:\n"
        "  - rule_id: R2\n"
        "    name: second\n"
        "    priority: 20\n"
        "    params:\n"
        "      keyword: forbidden\n"
        "  - rule_id: R1\n"
        "    name: first\n"
        "    priority: 10\n"
        "    params:\n"
        "      keyword: allow\n",
        encoding="utf-8",
    )
    engine = _KeywordRuleEngine(config_path=cfg)
    assert [r.rule_id for r in engine.list_rules()] == ["R1", "R2"]
    h1 = engine.config_hash
    assert h1 != "empty"

    results = engine.evaluate_all({"text": "this is forbidden"})
    assert [(r.rule_id, r.matched, r.passed) for r in results] == [("R1", False, True), ("R2", True, False)]

    cfg.write_text("rules: []\n", encoding="utf-8")
    h2 = engine.reload_rules()
    assert h2 != h1
    assert engine.list_rules() == []


def test_hsa_audit_rule_engine_inherits_base_rule_engine():
    engine = AuditRuleEngine()
    assert isinstance(engine, BaseRuleEngine)
