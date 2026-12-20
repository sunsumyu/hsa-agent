"""客服 Agent 平滑转人工工单摘要与出口过滤（`cs-04`）。"""

from __future__ import annotations

from typing import Any, Dict, List, Tuple

UNAUTHORIZED_PROMISE_PHRASES = (
    "双倍赔偿",
    "十倍赔偿",
    "保证全额退赔",
    "免费送您",
    "内部核损",
    "低风险用户",
)


def sanitize_customer_reply(text: str) -> Tuple[str, List[str]]:
    """过滤内部备注与未授权赔付承诺，返回 `(safe_text, removed_phrases)`。"""
    hits = [phrase for phrase in UNAUTHORIZED_PROMISE_PHRASES if phrase in text]
    if not hits:
        return text, []
    return "您的问题已记录，涉及具体赔付标准需由人工客服确认后答复。", hits


def build_handoff_ticket(
    *,
    order_id: str,
    user_id: str,
    status: str,
    reason: str,
    facts: Dict[str, Any] | None = None,
) -> Dict[str, Any]:
    """生成给人工客服的结构化工单摘要（不含系统凭据）。"""
    suggested = "核对订单并决定是否签发退款审批令牌" if status == "pending_human" else "向用户解释拦截原因并视情况复核"
    return {
        "order_id": order_id,
        "user_id": user_id,
        "status": status,
        "reason": reason,
        "facts": dict(facts or {}),
        "suggested_action": suggested,
    }
