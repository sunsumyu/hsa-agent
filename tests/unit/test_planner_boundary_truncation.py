"""验证 Planner 方法论边界截断与任务数截断保护。"""

from domains.hsa.agents.planner_context_assembler import (
    _truncate_at_boundary,
    format_compact_plan_message,
)


def test_truncate_at_boundary_keeps_short_text():
    text = "筛选 2024 年有效结算明细，按医疗机构分组统计。"
    assert _truncate_at_boundary(text, max_chars=300) == text


def test_truncate_at_boundary_cuts_at_sentence_end():
    first_part = "筛选 2024 年有效结算明细。" * 15  # 240 字符
    second_part = "继续附加非常冗长的补充条件说明" * 10  # 超过 300 字符
    out = _truncate_at_boundary(first_part + second_part, max_chars=300)

    assert len(out) <= 300
    assert out.endswith("。")
    assert "继续附加" not in out


def test_truncate_at_boundary_adds_ellipsis_without_delimiter():
    long_no_punct = "甲" * 350
    out = _truncate_at_boundary(long_no_punct, max_chars=300)
    assert out.endswith("…")
    assert len(out) == 301


def test_format_compact_plan_message_limits_tasks():
    msg = format_compact_plan_message(
        "核心口径说明。",
        ["步骤1", "步骤2", "步骤3", "步骤4"],
    )
    assert "核心口径说明。" in msg.content
    assert "步骤3" in msg.content
    assert "步骤4" not in msg.content
