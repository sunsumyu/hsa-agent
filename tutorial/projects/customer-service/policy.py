"""客服 Agent 退换货政策规则与窗口期门禁（`cs-02`）。"""

from __future__ import annotations

from datetime import date
from typing import Dict, Tuple

POLICY_CORPUS: Dict[str, str] = {
    "P-RETURN-7": "普通商品自签收之日起 7 天内支持无理由退货。",
    "P-QUALITY-15": "存在质量问题的商品自签收之日起 15 天内支持退换。",
    "P-NO-RETURN": "生鲜易腐与定制类商品除质量问题外不支持无理由退货。",
}

NON_RETURNABLE_CATEGORIES = frozenset({"perishable", "custom"})


def verify_policy_citation(policy_id: str, quote: str) -> bool:
    """确认政策引用确实出自本地权威政策条文。"""
    source = POLICY_CORPUS.get((policy_id or "").strip())
    cleaned = (quote or "").strip()
    return bool(source and cleaned and cleaned in source)


def check_return_eligibility(
    *,
    category: str,
    reason_type: str,  # "no_reason" | "quality"
    delivered_on: date | None,
    today: date,
) -> Tuple[bool, str, str]:
    """返回 `(allowed, policy_id, message)`。"""
    if reason_type == "no_reason" and category in NON_RETURNABLE_CATEGORIES:
        return False, "P-NO-RETURN", POLICY_CORPUS["P-NO-RETURN"]
    if delivered_on is None:
        return True, "P-RETURN-7", POLICY_CORPUS["P-RETURN-7"]
    days = (today - delivered_on).days
    if days < 0:
        return False, "P-RETURN-7", "签收日期晚于当前日期，需人工核查"
    if reason_type == "quality":
        if days > 15:
            return False, "P-QUALITY-15", "已超过质量问题 15 天退换窗口期"
        return True, "P-QUALITY-15", POLICY_CORPUS["P-QUALITY-15"]
    if days > 7:
        return False, "P-RETURN-7", "已超过 7 天无理由退货窗口期"
    return True, "P-RETURN-7", POLICY_CORPUS["P-RETURN-7"]
