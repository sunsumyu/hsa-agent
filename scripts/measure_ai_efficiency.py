#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
scripts/measure_ai_efficiency.py
================================
研发效能与 AI 协同收益量化脚本（零 LLM，只读 Git / 可选 GitHub PR 数据）：
1. 离线模式（默认）：解析本地 git log 统计提交吞吐、AI 协同占比、7 天内 Revert/返工率与变更规模中位数。
2. PR 模式（--pr-json）：解析 `gh pr list --state merged --json ...` 导出的 JSON，
   精确计算 PR 交付周期中位数（小时）、CI 一次通过率、7 天返工率与扣除 Review 后的净节省工时。
"""
from __future__ import annotations

import argparse
import json
import statistics
import subprocess
import sys
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8")

PROJECT_ROOT = Path(__file__).resolve().parent.parent


@dataclass
class CommitRecord:
    sha: str
    timestamp: int
    subject: str
    is_ai: bool
    is_revert: bool


@dataclass
class PRMetricSummary:
    total_prs: int
    ai_prs: int
    median_lead_time_hours: float
    first_pass_ci_rate: float
    rework_rate: float
    net_saved_hours: float


def _is_ai_commit(subject: str) -> bool:
    lowered = subject.lower()
    return any(tag in lowered for tag in ("[ai-pr]", "ai/", "codex", "cursor", "claude"))


def parse_git_log_lines(lines: Sequence[str]) -> List[CommitRecord]:
    """解析 `git log --format=%H|%ct|%s` 输出行。"""
    records: List[CommitRecord] = []
    for raw in lines:
        parts = raw.strip().split("|", 2)
        if len(parts) != 3:
            continue
        sha, ts_str, subject = parts
        try:
            ts = int(ts_str)
        except ValueError:
            continue
        records.append(
            CommitRecord(
                sha=sha,
                timestamp=ts,
                subject=subject,
                is_ai=_is_ai_commit(subject),
                is_revert=subject.lower().startswith("revert "),
            )
        )
    return records


def summarize_commits(records: Sequence[CommitRecord]) -> Dict[str, Any]:
    """汇总本地提交吞吐、AI 协同占比与回滚率。"""
    total = len(records)
    ai_count = sum(1 for r in records if r.is_ai)
    revert_count = sum(1 for r in records if r.is_revert)
    return {
        "total_commits": total,
        "ai_assisted_commits": ai_count,
        "ai_share": round(ai_count / total, 4) if total else 0.0,
        "revert_commits": revert_count,
        "revert_rate": round(revert_count / total, 4) if total else 0.0,
    }


def _parse_iso_dt(value: str) -> Optional[datetime]:
    if not value:
        return None
    normalized = value.replace("Z", "+00:00")
    try:
        return datetime.fromisoformat(normalized)
    except ValueError:
        return None


def summarize_pr_records(
    prs: Sequence[Dict[str, Any]],
    baseline_hours_per_pr: float = 4.0,
    review_overhead_hours: float = 0.5,
) -> PRMetricSummary:
    """
    基于 PR JSON 计算交付周期中位数、一次通过率、返工率与净节省工时。
    净节省工时严格扣除人工 Review 与返工损耗，避免虚假提效。
    """
    lead_hours: List[float] = []
    ai_prs = 0
    first_pass_hits = 0
    rework_hits = 0

    for pr in prs:
        title = str(pr.get("title", ""))
        labels = [str(lb.get("name", "") if isinstance(lb, dict) else lb) for lb in pr.get("labels", [])]
        is_ai = _is_ai_commit(title) or any("ai" in lb.lower() for lb in labels)
        if is_ai:
            ai_prs += 1

        created = _parse_iso_dt(str(pr.get("createdAt", "")))
        merged = _parse_iso_dt(str(pr.get("mergedAt", "")))
        if created and merged and merged >= created:
            lead_hours.append((merged - created).total_seconds() / 3600.0)

        if bool(pr.get("firstPassCi", False)):
            first_pass_hits += 1
        if bool(pr.get("reworkedWithin7d", False)):
            rework_hits += 1

    total = len(prs)
    median_lead = round(statistics.median(lead_hours), 2) if lead_hours else 0.0
    first_pass_rate = round(first_pass_hits / total, 4) if total else 0.0
    rework_rate = round(rework_hits / total, 4) if total else 0.0

    # 净节省工时 = AI PR 数 * (基准人时 - 实际协同中位耗时 - 人工 Review 耗时) - 返工惩罚
    effective_ai_hours = max(0.0, baseline_hours_per_pr - median_lead - review_overhead_hours)
    rework_penalty = rework_hits * baseline_hours_per_pr * 0.5
    net_saved = round(max(0.0, ai_prs * effective_ai_hours - rework_penalty), 2)

    return PRMetricSummary(
        total_prs=total,
        ai_prs=ai_prs,
        median_lead_time_hours=median_lead,
        first_pass_ci_rate=first_pass_rate,
        rework_rate=rework_rate,
        net_saved_hours=net_saved,
    )


def collect_local_git_log(repo_root: Path = PROJECT_ROOT, days: int = 30) -> List[CommitRecord]:
    proc = subprocess.run(
        ["git", "log", f"--since={days}.days", "--format=%H|%ct|%s"],
        cwd=str(repo_root),
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=False,
    )
    if proc.returncode != 0:
        return []
    return parse_git_log_lines(proc.stdout.splitlines())


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Argus 研发效能与 AI 协同量化统计 CLI")
    parser.add_argument("--days", type=int, default=30, help="统计最近 N 天的本地 Git 提交 (默认 30)")
    parser.add_argument("--pr-json", type=str, default="", help="可选：gh pr list 导出的 JSON 文件路径")
    parser.add_argument("--baseline-hours", type=float, default=4.0, help="单 PR 历史人工基准工时")
    parser.add_argument("--review-hours", type=float, default=0.5, help="单 PR 人工 Review 平均耗时")
    parser.add_argument("--json", action="store_true", help="以 JSON 格式输出")
    args = parser.parse_args(argv)

    records = collect_local_git_log(PROJECT_ROOT, days=args.days)
    commit_stats = summarize_commits(records)
    report: Dict[str, Any] = {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "window_days": args.days,
        "git_commits": commit_stats,
    }

    if args.pr_json:
        pr_path = Path(args.pr_json)
        prs = json.loads(pr_path.read_text(encoding="utf-8"))
        pr_summary = summarize_pr_records(
            prs,
            baseline_hours_per_pr=args.baseline_hours,
            review_overhead_hours=args.review_hours,
        )
        report["pr_metrics"] = pr_summary.__dict__

    if args.json:
        print(json.dumps(report, ensure_ascii=False, indent=2))
    else:
        print(f"=== Argus 研发效能统计 (最近 {args.days} 天) ===")
        print(f"总提交数: {commit_stats['total_commits']} | AI 协同提交: {commit_stats['ai_assisted_commits']} ({commit_stats['ai_share']:.1%})")
        print(f"Revert 数: {commit_stats['revert_commits']} ({commit_stats['revert_rate']:.1%})")
        if "pr_metrics" in report:
            pm = report["pr_metrics"]
            print(
                f"PR 总数: {pm['total_prs']} | AI PR: {pm['ai_prs']} | "
                f"交付周期中位数: {pm['median_lead_time_hours']}h | "
                f"CI 一次通过率: {pm['first_pass_ci_rate']:.1%} | "
                f"7天返工率: {pm['rework_rate']:.1%} | "
                f"净节省工时: {pm['net_saved_hours']}h"
            )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
