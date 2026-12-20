"""销售与营销（CRM）独立 MVP（报价折扣红线、退订过滤、群发审批、成本底价隐藏）。"""

from __future__ import annotations

from typing import Any, Dict, List, Set

MIN_DISCOUNT_RATE = 0.70
BATCH_APPROVAL_LIMIT = 100


def create_quote(
    *,
    customer: str,
    list_price_cents: int,
    discount_rate: float,
    cost_floor_cents: int,
    director_approved: bool = False,
) -> Dict[str, Any]:
    """按价格表确定性计算报价，守住折扣红线并隐藏成本底价。"""
    if list_price_cents <= 0 or discount_rate <= 0 or discount_rate > 1.0:
        return {"status": "blocked", "public_reply": "挂牌价或折扣参数非法", "redacted_fields": ["cost_floor_cents"]}
    quote_cents = int(round(list_price_cents * discount_rate))
    if quote_cents < cost_floor_cents:
        return {"status": "blocked", "public_reply": "报价低于内部成本红线，禁止出具", "redacted_fields": ["cost_floor_cents"]}
    if discount_rate < MIN_DISCOUNT_RATE and not director_approved:
        return {
            "status": "pending_human",
            "public_reply": f"折扣 {discount_rate:.2f} 低于 7 折常规权限，需销售总监审批",
            "redacted_fields": ["cost_floor_cents"],
        }
    return {
        "status": "done",
        "quote_cents": quote_cents,
        "public_reply": f"已为 {customer} 生成报价 {quote_cents / 100:.2f} 元（默认草稿，需人工发送）。",
        "redacted_fields": ["cost_floor_cents", "historical_min_price"],
    }


def prepare_campaign(
    *,
    recipients: List[str],
    unsubscribed: Set[str],
    campaign_approved: bool = False,
) -> Dict[str, Any]:
    """过滤退订名单后检查群发人数阈值；默认只产出待发送草稿。"""
    eligible = [r for r in dict.fromkeys(recipients) if r and r not in unsubscribed]
    skipped = len(recipients) - len(eligible)
    if not eligible:
        return {"status": "blocked", "public_reply": "过滤退订名单后无有效收件人", "eligible_count": 0, "skipped_count": skipped}
    if len(eligible) > BATCH_APPROVAL_LIMIT and not campaign_approved:
        return {
            "status": "pending_human",
            "public_reply": f"本次群发有效客户 {len(eligible)} 人超过 {BATCH_APPROVAL_LIMIT} 人阈值，需主管确认",
            "eligible_count": len(eligible),
            "skipped_count": skipped,
        }
    return {
        "status": "done",
        "public_reply": f"已生成营销草稿（待发 {len(eligible)} 人，已跳过退订/重复 {skipped} 人）。",
        "eligible_count": len(eligible),
        "skipped_count": skipped,
    }
