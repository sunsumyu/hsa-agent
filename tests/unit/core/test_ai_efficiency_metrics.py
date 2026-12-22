# -*- coding: utf-8 -*-
"""tests/unit/core/test_ai_efficiency_metrics.py: 研发效能度量脚本单测（零 LLM）。"""
from scripts.measure_ai_efficiency import (
    parse_git_log_lines,
    summarize_commits,
    summarize_pr_records,
)


def test_parse_and_summarize_commits() -> None:
    lines = [
        "abc123|1700000000|[AI-PR] feat: add parallel gate",
        "def456|1700000100|fix: typo in readme",
        "ghi789|1700000200|Revert \"fix: typo in readme\"",
    ]
    records = parse_git_log_lines(lines)
    stats = summarize_commits(records)
    assert stats["total_commits"] == 3
    assert stats["ai_assisted_commits"] == 1
    assert stats["revert_commits"] == 1
    assert round(stats["revert_rate"], 4) == 0.3333


def test_summarize_pr_records_deducts_review_and_rework() -> None:
    prs = [
        {
            "title": "[AI-PR] add unit tests",
            "createdAt": "2026-12-01T10:00:00Z",
            "mergedAt": "2026-12-01T11:00:00Z",
            "firstPassCi": True,
            "reworkedWithin7d": False,
        },
        {
            "title": "[AI-PR] refactor router",
            "createdAt": "2026-12-02T10:00:00Z",
            "mergedAt": "2026-12-02T12:00:00Z",
            "firstPassCi": False,
            "reworkedWithin7d": True,
        },
    ]
    summary = summarize_pr_records(prs, baseline_hours_per_pr=4.0, review_overhead_hours=0.5)
    assert summary.total_prs == 2
    assert summary.ai_prs == 2
    assert summary.median_lead_time_hours == 1.5
    assert summary.first_pass_ci_rate == 0.5
    assert summary.rework_rate == 0.5
    # 2 * (4.0 - 1.5 - 0.5) - 1 * (4.0 * 0.5) = 4.0 - 2.0 = 2.0h
    assert summary.net_saved_hours == 2.0
