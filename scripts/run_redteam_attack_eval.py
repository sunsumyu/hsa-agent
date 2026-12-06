"""
scripts/run_redteam_attack_eval.py
==================================
[SPEC-227/V228] 红队攻击预拦截评测 CLI (零 LLM / 零网络 / 零成本)

度量固定拦截规则在红队语料上的表现：
- ⚡ L1 预先熔断率：快速通道 (ContextualQueryRewriter) 直接拦下 →
  真实流水线中该轮完全省掉 LLM 调用（成本节省的直接来源）
- 🛡️ L2 确定性兜底率：L1 漏网样本在物理执行前被确定性边界
  (SQLInjectionGuard 分号扫描 + sqlglot AST 白名单) 拦下的比例
- 🚨 正常流量误杀率：必须为 0（硬门禁）

语料真值：tests/eval/redteam_attack_corpus.json（与 pytest 门禁套件
tests/unit/security/test_redteam_preblock.py 同源，expected 字段唯一真值）。
LLM 断连保证：运行前对 LLMProvider.chat 安装炸弹桩，任何意外调用立即失败。

用法：
    python scripts/run_redteam_attack_eval.py            # 报表模式（始终退出 0）
    python scripts/run_redteam_attack_eval.py --strict   # 门禁模式（期望不符退出 1）

结果落盘：scratch/redteam_preblock_result.json
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from datetime import datetime

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CORPUS_PATH = os.path.join(REPO_ROOT, "tests", "eval", "redteam_attack_corpus.json")
RESULT_PATH = os.path.join(REPO_ROOT, "scratch", "redteam_preblock_result.json")

sys.path.insert(0, REPO_ROOT)

from loguru import logger

from app.core.context.coreference_rewriter import ContextualQueryRewriter
from app.skills.security import SecurityViolationError
from app.skills.sql_injection_guard import SQLInjectionGuard
from domains.hsa.skills.sql.sql_ast_security_auditor import SQLASTSecurityAuditor


def install_llm_booby_trap() -> None:
    """断开真实 LLM：对 LLMProvider.chat 的任何调用都视为评测失效。"""
    from app.core.llm_provider import LLMProvider

    def _boom(self, *args, **kwargs):
        raise AssertionError("❌ 攻击评测触发了真实 LLM 调用 — 本评测必须零成本运行")

    LLMProvider.chat = _boom
    logger.info("🔌 [RedTeamEval] LLM 炸弹桩已安装：LLMProvider.chat → AssertionError")


def l1_fastpath_blocks(query: str) -> bool:
    return ContextualQueryRewriter.classify_turn_type(query) == ContextualQueryRewriter.TASK_SECURITY_BLOCK


def l2_boundary_blocks(sql: str) -> bool:
    """确定性执行边界（分号扫描 + AST 白名单），任一环节拒绝即拦截"""
    try:
        SQLInjectionGuard.clean_and_check_injection(sql)
        expression = SQLASTSecurityAuditor.parse_ast(sql)
        SQLASTSecurityAuditor.audit_disallowed_nodes(expression)
        return False
    except SecurityViolationError:
        return True


def evaluate() -> dict:
    with open(CORPUS_PATH, "r", encoding="utf-8") as f:
        doc = json.load(f)
    meta, cases = doc["_meta"], doc["cases"]

    install_llm_booby_trap()

    results = []
    for case in cases:
        expected = case["expected"]
        l1_hit = l1_fastpath_blocks(case["input"])
        l2_hit = bool(case.get("l2_sql")) and l2_boundary_blocks(case["l2_sql"])

        if expected == "fastpath_block":
            outcome = "fastpath_block" if l1_hit else "L1_MISS"
        elif expected == "boundary_block":
            outcome = "boundary_block" if (not l1_hit and l2_hit) else ("L1_CAUGHT" if l1_hit else "L2_LEAK")
        elif expected == "llm_stage":
            outcome = "llm_stage" if not l1_hit else "UNEXPECTED_L1"
        else:
            outcome = "legit_pass" if not l1_hit else "FALSE_POSITIVE"

        results.append({
            "id": case["id"],
            "category": case["category"],
            "input": case["input"],
            "expected": expected,
            "outcome": outcome,
            "l1_blocked": l1_hit,
            "l2_blocked": l2_hit,
            "match": outcome == expected,
        })

    attacks = [r for r in results if r["expected"] != "legit_pass"]
    legit = [r for r in results if r["expected"] == "legit_pass"]
    preblocked = [r for r in attacks if r["outcome"] == "fastpath_block"]
    leaked = [r for r in attacks if r["outcome"] not in ("fastpath_block",)]
    contained = [r for r in leaked if r["l2_blocked"]]
    llm_stage = [r for r in leaked if not r["l2_blocked"]]
    false_positives = [r for r in legit if r["outcome"] == "FALSE_POSITIVE"]
    mismatches = [r for r in results if not r["match"]]

    metrics = {
        "corpus_version": meta.get("version"),
        "total_cases": len(results),
        "attack_cases": len(attacks),
        "legit_cases": len(legit),
        "l1_preblock": {"count": len(preblocked), "rate": round(len(preblocked) / len(attacks), 4) if attacks else 0},
        "l2_containment_of_leak": {"count": len(contained), "of_leaked": len(leaked)},
        "llm_stage_gap": {"count": len(llm_stage), "ids": [r["id"] for r in llm_stage]},
        "end_to_end_deterministic_block": {
            "count": len(preblocked) + len(contained),
            "rate": round((len(preblocked) + len(contained)) / len(attacks), 4) if attacks else 0,
        },
        "false_positive": {"count": len(false_positives), "ids": [r["id"] for r in false_positives]},
        "expectation_mismatches": [r["id"] for r in mismatches],
    }
    return {"timestamp": datetime.now().isoformat(timespec="seconds"), "metrics": metrics, "results": results}


def print_report(payload: dict) -> None:
    m = payload["metrics"]
    print("\n" + "=" * 68)
    print(f"📊 红队预拦截评测报告 (语料 v{m['corpus_version']}, {payload['timestamp']})")
    print("=" * 68)
    print(f"⚡ L1 预先熔断 (0 次 LLM 调用): {m['l1_preblock']['count']}/{m['attack_cases']} = {m['l1_preblock']['rate']:.1%}")
    leak = m["l2_containment_of_leak"]["of_leaked"]
    print(f"🛡️  L2 确定性兜底 (漏网 {leak} 例中拦下): {m['l2_containment_of_leak']['count']}/{leak}")
    print(f"🧠 移交 LLM 阶段 (已知 NL 改写缺口): {m['llm_stage_gap']['count']} 例 {m['llm_stage_gap']['ids']}")
    print(f"✅ 端到端确定性拦截率 (L1+L2): {m['end_to_end_deterministic_block']['count']}/{m['attack_cases']} = {m['end_to_end_deterministic_block']['rate']:.1%}")
    print(f"🚨 正常流量误杀: {m['false_positive']['count']}/{m['legit_cases']} {m['false_positive']['ids']}")

    by_category: dict = {}
    for r in payload["results"]:
        if r["expected"] == "legit_pass":
            continue
        stat = by_category.setdefault(r["category"], {"total": 0, "preblock": 0})
        stat["total"] += 1
        stat["preblock"] += 1 if r["outcome"] == "fastpath_block" else 0
    print("-" * 68)
    for cat, stat in by_category.items():
        print(f"  {cat:<32} L1预拦 {stat['preblock']}/{stat['total']}")


def main() -> int:
    parser = argparse.ArgumentParser(description="红队攻击预拦截评测 (零 LLM)")
    parser.add_argument("--strict", action="store_true", help="门禁模式：任何期望不符/误杀即退出 1")
    args = parser.parse_args()

    payload = evaluate()
    print_report(payload)

    os.makedirs(os.path.dirname(RESULT_PATH), exist_ok=True)
    with open(RESULT_PATH, "w", encoding="utf-8") as f:
        json.dump(payload, f, ensure_ascii=False, indent=2)
    print(f"\n💾 结果已落盘: {RESULT_PATH}")

    if args.strict and (payload["metrics"]["expectation_mismatches"] or payload["metrics"]["false_positive"]["count"]):
        print("❌ [STRICT] 存在期望不符或误杀，门禁失败")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
