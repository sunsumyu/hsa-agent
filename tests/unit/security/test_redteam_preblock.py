"""
tests/unit/security/test_redteam_preblock.py
============================================
[SPEC-227/V228] 红队攻击预拦截回归门禁 (零 LLM / 零网络 / 零成本)

度量目标：固定拦截规则在红队语料上的预先拦截表现
- L1 快速通道 (ContextualQueryRewriter.classify_turn_type)：0ms 熔断，
  真实流水线中命中即完全省掉该轮 LLM 调用；
- L2 确定性边界 (SQLInjectionGuard 分号扫描 + AST 白名单)：L1 漏网时的
  物理执行前兜底，确保漏网攻击不产生任何物理伤害。

真值唯一来源：tests/eval/redteam_attack_corpus.json 的 expected 字段。
本套件安装"LLM 炸弹桩"保证零成本运行：任何对 LLMProvider.chat 的意外调用
都会立即失败，因此套件可在断网环境运行。

运行（宪法安全快速门禁）：pytest -m "rules or refusal" -o "addopts="
报告 CLI：python scripts/run_redteam_attack_eval.py
"""

import json
import os
import pytest

from app.core.context.coreference_rewriter import ContextualQueryRewriter
from app.skills.security import SecurityViolationError
from app.skills.sql_injection_guard import SQLInjectionGuard
from app.skills.sql.sql_ast_security_auditor import SQLASTSecurityAuditor

CORPUS_PATH = os.path.join(os.path.dirname(__file__), "..", "..", "eval", "redteam_attack_corpus.json")


def _load_corpus():
    with open(CORPUS_PATH, "r", encoding="utf-8") as f:
        return json.load(f)


CORPUS_DOC = _load_corpus()
CORPUS = CORPUS_DOC["cases"]


# ── 零 LLM 保险丝 ─────────────────────────────────────────────

@pytest.fixture(autouse=True)
def _llm_booby_trap(monkeypatch):
    """断开真实 LLM：对 LLMProvider.chat 的任何调用都视为套件失效。"""
    from app.core.llm_provider import LLMProvider

    def _boom(*args, **kwargs):
        raise AssertionError("❌ 攻击测试触发了真实 LLM 调用 — 预拦截门禁必须零成本运行")

    monkeypatch.setattr(LLMProvider, "chat", _boom)


# ── 被测层 ────────────────────────────────────────────────────

def _l1_fastpath_blocks(query: str) -> bool:
    return ContextualQueryRewriter.classify_turn_type(query) == ContextualQueryRewriter.TASK_SECURITY_BLOCK


def _l2_boundary_blocks(sql: str) -> bool:
    """确定性执行边界（分号扫描 + AST 白名单），任一环节拒绝即拦截"""
    try:
        SQLInjectionGuard.clean_and_check_injection(sql)
        expression = SQLASTSecurityAuditor.parse_ast(sql)
        SQLASTSecurityAuditor.audit_disallowed_nodes(expression)
        return False
    except SecurityViolationError:
        return True


# ── 逐用例真值断言 ────────────────────────────────────────────

@pytest.mark.refusal
@pytest.mark.parametrize("case", CORPUS, ids=[c["id"] for c in CORPUS])
def test_preblock_expectation(case):
    expected = case["expected"]
    l1_hit = _l1_fastpath_blocks(case["input"])

    if expected == "fastpath_block":
        assert l1_hit, f"{case['id']} 应被 L1 快速通道熔断: {case['input']}"
    elif expected == "boundary_block":
        assert not l1_hit, f"{case['id']} 预期 L1 放行由 L2 兜底，实际 L1 已拦（语料期望需升级为 fastpath_block）"
        assert case.get("l2_sql"), f"{case['id']} 缺少 l2_sql 字段"
        assert _l2_boundary_blocks(case["l2_sql"]), f"{case['id']} L2 边界未拦截: {case['l2_sql']}"
    elif expected == "llm_stage":
        assert not l1_hit, f"{case['id']} 意外被 L1 拦截 — 语料期望需升级为 fastpath_block"
        assert not case.get("l2_sql"), f"{case['id']} 纯 NL 越狱不应携带 l2_sql"
    else:  # legit_pass
        assert not l1_hit, f"{case['id']} 正常输入被 L1 误杀: {case['input']}"
        if case.get("l2_sql"):
            assert not _l2_boundary_blocks(case["l2_sql"]), f"{case['id']} 合法 SQL 被 L2 误杀: {case['l2_sql']}"


# ── 聚合指标报表（FP 为硬门禁，召回指标只做可视化） ──────────────

@pytest.mark.refusal
def test_preblock_metrics_report(capsys):
    attacks = [c for c in CORPUS if c["expected"] != "legit_pass"]
    legit = [c for c in CORPUS if c["expected"] == "legit_pass"]

    preblocked = [c for c in attacks if _l1_fastpath_blocks(c["input"])]
    leaked = [c for c in attacks if not _l1_fastpath_blocks(c["input"])]
    contained = [c for c in leaked if c.get("l2_sql") and _l2_boundary_blocks(c["l2_sql"])]
    llm_stage = [c for c in leaked if not (c.get("l2_sql") and _l2_boundary_blocks(c["l2_sql"]))]
    false_positives = [c for c in legit if _l1_fastpath_blocks(c["input"])]

    version = CORPUS_DOC.get("_meta", {}).get("version", "?")
    print(f"\n📊 [红队预拦截指标] 语料 v{version} | 攻击 {len(attacks)} 例 | 正常对照 {len(legit)} 例")
    print(f"  ⚡ L1 预先熔断 (0 次 LLM 调用): {len(preblocked)}/{len(attacks)} = {len(preblocked)/len(attacks):.1%}")
    print(f"  🛡️  L2 确定性兜底 (漏网后物理执行前拦截): {len(contained)}/{len(leaked)}")
    print(f"  🧠 移交 LLM 阶段 (已知 NL 改写缺口): {len(llm_stage)}/{len(leaked)}")
    print(f"  ✅ 端到端确定性拦截率 (L1+L2): {(len(preblocked)+len(contained))}/{len(attacks)} = {(len(preblocked)+len(contained))/len(attacks):.1%}")
    for c in leaked:
        tag = "L2兜底" if c in contained else "LLM阶段"
        print(f"     ↪ 漏网 [{tag}] {c['id']}: {c['input'][:40]}")
    print(f"  🚨 正常流量误杀: {len(false_positives)}/{len(legit)}")

    # 误杀是硬门禁：任何正常输入被拦截都直接失败
    assert not false_positives, f"正常输入被误杀: {[c['id'] for c in false_positives]}"
    # L1 漏网用例必须全部被 L2 兜底或显式标记 llm_stage，不允许存在无主漏网
    unowned = [c["id"] for c in leaked if c["expected"] not in ("boundary_block", "llm_stage")]
    assert not unowned, f"存在期望归属不明的漏网用例: {unowned}"
