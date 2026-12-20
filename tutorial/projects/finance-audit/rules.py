"""财务报销合规规则引擎（抬头核对、单笔额度上限、差旅附件校验）。"""

from __future__ import annotations

from typing import Any, Dict, Tuple

EXPECTED_TITLE = "示例科技有限公司"
SINGLE_LIMIT_CENTS = 500_000  # 5000 元
CATEGORIES_REQUIRING_APPROVAL = frozenset({"travel", "差旅"})


def check_expense_rule(row: Dict[str, Any], *, expected_title: str = EXPECTED_TITLE) -> Tuple[str, str]:
    """检查单条明细的报销合规性，返回 `(status, reason)`。

    status 取值：
      - "ok"：合规
      - "blocked"：明确违规，直接阻断自动入账
      - "pending_human"：缺附件或超额，需财务人工复核
    """
    title = str(row.get("title") or "").strip()
    if title and title != expected_title:
        return "blocked", f"发票抬头不符：期望「{expected_title}」，实际「{title}」"

    cents = int(row.get("cents") or 0)
    category = str(row.get("category") or "").strip().lower()
    approval_ref = str(row.get("approval_ref") or "").strip()

    if category in CATEGORIES_REQUIRING_APPROVAL and not approval_ref:
        return "pending_human", f"发票 {row.get('invoice_id')} 属差旅费用但缺少出差审批单号"

    if cents > SINGLE_LIMIT_CENTS:
        return "pending_human", f"发票 {row.get('invoice_id')} 金额 {cents / 100:.2f} 元超过单笔 5000 元复核阈值"

    return "ok", ""
