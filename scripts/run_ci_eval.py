# -*- coding: utf-8 -*-
"""
scripts/run_ci_eval.py
======================
[CI/CD 自动化门禁脚本] 医保审计智能体质量评测与数据集同步 CLI
基于 Matt Pocock 架构契约构建，调用 AuditEvaluationService 深模块。

用法：
1. 本地脱机快速回归 (适合 Git PR / 无云端凭据的 CI runner)：
   python scripts/run_ci_eval.py --mode local --dataset tests/eval/golden_dataset.json

2. 线上 LangSmith 批量评测 (适合 Nightly Build / 模型调优评估)：
   python scripts/run_ci_eval.py --mode cloud --dataset medical-audit-golden-cases

3. 本地黄金数据集一键同步至云端：
   python scripts/run_ci_eval.py --sync tests/eval/golden_dataset.json --name medical-audit-golden-cases
"""

import sys
import os
import argparse

# 设置 UTF-8 输出
if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8")

# 引入项目根目录
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from dotenv import load_dotenv
load_dotenv()

from app.core.bootstrap import register_services
from app.core.container import ServiceProvider


def _run_legal_benchmark_gate(threshold: float) -> bool:
    """运行法律领域零 Token 对抗式基准评测门禁。"""
    from domains.legal.eval.legal_benchmark import LegalBenchmarkRunner

    report = LegalBenchmarkRunner().run_all()
    print("=" * 70)
    print(f"⚖️ 法律智能体对抗评测门禁 ({report.passed_cases}/{report.total_cases} = {report.overall_pass_rate:.2%}, 阈值: {threshold:.0%})")
    for dim in report.dimensions:
        print(f"  - {dim.dimension}: {dim.passed}/{dim.total} ({dim.pass_rate:.2%})")
    failed = [r for r in report.results if not r.passed]
    for r in failed:
        print(f"  [FAIL] {r.case_id}: {r.description} -> {r.detail}")
    print("=" * 70)
    return report.overall_pass_rate >= threshold and report.total_cases > 0


def _print_professional_scorecard(report, compare_last: bool, store) -> None:
    """Print 5-dimensional evaluation scorecard and optional regression diff."""
    s = report.summary
    fmt_pct = lambda v: f"{v:.2%}" if v is not None else "未采样"
    fmt_ms = lambda v: f"{v:.1f}ms" if v is not None else "未采样"
    print("=" * 72)
    print(f"📊 Argus 5 维专业评测计分卡 | Run: {report.run_id} | Suite: {report.suite_name} ({report.mode})")
    print("=" * 72)
    print(f"1. 任务完成率:   {s.task_completion_rate:.2%} ({s.passed_cases}/{s.total_cases})")
    print(f"2. 工具成功率:   首轮 {fmt_pct(s.tool_first_pass_rate)} | 终态 {fmt_pct(s.tool_final_success_rate)} (总调用: {s.tool_calls_total})")
    print(f"3. 首 Token 耗时: P50 {fmt_ms(s.ttft_p50_ms)} | P95 {fmt_ms(s.ttft_p95_ms)} | E2E均值 {s.e2e_avg_ms:.1f}ms")
    print(f"4. 幻觉比例:     总 {s.hallucination_rate:.2%} (数值 {s.numeric_hallucination_rate:.2%}, 引文 {s.citation_hallucination_rate:.2%}, 误调 {s.tool_hallucination_rate:.2%})")
    print(
        f"5. 调用成本:     总 ${s.total_cost_usd:.6f} | 单题均 ${s.avg_cost_usd_per_case:.6f} | "
        f"Tokens {s.total_tokens:,} | PromptCache命中率 {fmt_pct(s.prompt_cache_hit_rate)} ({s.total_cached_input_tokens:,} tok)"
    )
    print(f"6. 路由可观察性: 跳过 {s.total_routing_skips} | 回退 {s.total_routing_fallbacks} | 规则数 {len(s.metrics_by_rule_id)}")
    for rid, rm in s.metrics_by_rule_id.items():
        print(
            f"   - {rid}: cases={int(rm['cases'])}, hits={int(rm['total_hits'])}, "
            f"pass={rm['pass_rate']:.2%}, avg_cost=${rm['avg_cost_usd']:.6f}, avg_fb={rm['avg_fallbacks']:.2f}"
        )
    if report.gate_failures:
        print("门禁未通过项:")
        for msg in report.gate_failures:
            print(f"  - {msg}")
    if compare_last and store is not None:
        runs = store.list_runs(limit=2, suite_name=report.suite_name)
        if len(runs) >= 2:
            diff = store.compare_runs(runs[1].run_id, runs[0].run_id)
            print(f"对比上一次 ({runs[1].run_id}): gate={diff.gate_changed}, delta={diff.metric_deltas}")
    print("=" * 72)


def main():
    parser = argparse.ArgumentParser(description="Argus 自动化评测与数据飞轮同步工具")
    parser.add_argument("--mode", choices=["local", "cloud", "legal", "live"], default="local", help="评测模式：local(医保脱机)、cloud(云端)、legal(法律门禁) 或 live(端到端实跑)")
    parser.add_argument("--dataset", default="tests/eval/golden_dataset.json", help="数据集路径或云端名称")
    parser.add_argument("--sync", help="同步本地 JSON 用例集到 LangSmith 云端 (传入 JSON 路径)")
    parser.add_argument("--name", default="medical-audit-golden-cases", help="同步到云端时的目标数据集名称")
    parser.add_argument("--threshold", type=float, default=0.90, help="发布合格门禁阈值 (默认 0.90 即 90%)")
    parser.add_argument("--include-legal", action="store_true", help="在 local/cloud 模式下同时执行法律对抗门禁")
    parser.add_argument("--professional", action="store_true", help="启用 5 维专业评测计分卡模式")
    parser.add_argument("--save", action="store_true", help="将评测结果持久化至 data/eval_history.db")
    parser.add_argument("--export-md", help="导出 Markdown 5 维评测报告到指定路径")
    parser.add_argument("--max-hallucination", type=float, default=0.05, help="最大允许幻觉率门限 (默认 0.05)")
    parser.add_argument("--compare-last", action="store_true", help="与同套件最近一次历史记录做回归对比")
    args = parser.parse_args()

    if args.professional or args.mode == "live":
        register_services()
        eval_svc = ServiceProvider.resolve("evaluation_service")
        eval_svc.pass_threshold = args.threshold
        target = "legal_benchmark" if args.mode == "legal" else args.dataset
        report = eval_svc.run_professional_suite(
            target,
            mode=args.mode,
            min_task_completion_rate=args.threshold,
            max_hallucination_rate=args.max_hallucination,
            save=(args.save or args.compare_last),
        )
        store = eval_svc.get_history_store() if (args.save or args.compare_last) else None
        _print_professional_scorecard(report, args.compare_last, store)
        if args.export_md:
            from app.core.evaluation.runner import EvaluationSuiteRunner

            md_text = EvaluationSuiteRunner.export_markdown_report(report)
            with open(args.export_md, "w", encoding="utf-8") as mf:
                mf.write(md_text)
            print(f"📝 Markdown 评测报告已导出: {args.export_md}")
        sys.exit(0 if report.gate_passed else 1)

    if args.mode == "legal":
        ok = _run_legal_benchmark_gate(args.threshold)
        sys.exit(0 if ok else 1)

    # 初始化受管服务
    register_services()
    eval_svc = ServiceProvider.resolve("evaluation_service")
    eval_svc.pass_threshold = args.threshold

    # 1. 执行同步
    if args.sync:
        print(f">>> 正在同步本地数据集 [{args.sync}] 到 LangSmith 云端 [{args.name}]...")
        try:
            count = eval_svc.sync_dataset_to_langsmith(
                dataset_name=args.name,
                file_path=args.sync
            )
            print(f"🎉 成功同步 {count} 条黄金用例到云端数据集: {args.name}")
            sys.exit(0)
        except Exception as e:
            print(f"❌ 同步失败: {e}")
            sys.exit(1)

    # 2. 执行评测
    print("=" * 70)
    print(f"🚀 开始执行审计质量评测 (模式: {args.mode.upper()}, 目标: {args.dataset}, 门禁阈值: {args.threshold:.0%})")
    print("=" * 70)

    try:
        if args.mode == "local":
            summary = eval_svc.evaluate_local_dataset(args.dataset)
        else:
            summary = eval_svc.evaluate_dataset(args.dataset)

        print(f"用例总数:          {summary.total_examples}")
        print(f"SQL 语法合规率:    {summary.sql_accuracy:.2%}")
        print(f"违规金额吻合度:    {summary.amount_precision:.2%}")
        print(f"评测仪表盘链接:    {summary.experiment_url}")
        print("=" * 70)

        legal_ok = True
        if args.include_legal:
            legal_ok = _run_legal_benchmark_gate(args.threshold)

        if summary.is_passing and legal_ok:
            print(f"✅ [PASS] 核心质量指标达到 {args.threshold:.0%} 门禁标准，准予合并发版！")
            sys.exit(0)
        else:
            print(f"❌ [FAIL] 核心质量指标未达到 {args.threshold:.0%} 门禁标准，阻断 CI/CD 流水线！")
            sys.exit(1)

    except Exception as e:
        print(f"💥 评测执行异常: {e}")
        sys.exit(1)


if __name__ == "__main__":
    main()
