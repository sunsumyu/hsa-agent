"""客服售后 Agent 独立编排层（`cs-03` + `cs-04`）：整合订单适配器、政策门禁、幂等退款流水与工单摘要。"""

from __future__ import annotations

import sqlite3
from contextlib import closing
from datetime import date
from pathlib import Path
from typing import Any, Dict, Optional

import handoff
import policy
import plugin as refund_plugin
from orders import OrderPort


def _init_ledger(db_path: Path | str) -> None:
    refund_plugin.init_store(db_path)
    with closing(sqlite3.connect(db_path)) as conn:
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS refund_ledger (
                idempotency_key TEXT PRIMARY KEY,
                order_id TEXT NOT NULL,
                refund_cents INTEGER NOT NULL
            )
            """
        )
        conn.commit()


def process_refund_request(
    *,
    order_port: OrderPort,
    db_path: Path | str,
    user_id: str,
    order_id: str,
    refund_cents: Any,
    idempotency_key: str,
    reason_type: str = "no_reason",
    today: Optional[date] = None,
    confirm_token: str = "",
) -> Dict[str, Any]:
    """端到端处理一笔退款请求：归属校验 -> 政策窗口期 -> 余额上限 -> 幂等锁 -> 审批令牌 -> 出口过滤。"""
    _init_ledger(db_path)
    eff_today = today or date.today()

    # 1. 幂等键防重复提交
    cleaned_key = (idempotency_key or "").strip()
    if not cleaned_key:
        return _deny(order_id, user_id, "blocked", "缺少幂等键 idempotency_key")
    with closing(sqlite3.connect(db_path)) as conn:
        if conn.execute("SELECT 1 FROM refund_ledger WHERE idempotency_key = ?", (cleaned_key,)).fetchone():
            return _deny(order_id, user_id, "blocked", "重复退款请求，已按幂等键拦截")

    # 2. 订单存在与归属权校验
    try:
        order = order_port.get_order_for_user(order_id, user_id)
    except (PermissionError, LookupError) as exc:
        return _deny(order_id, user_id, "blocked", str(exc))

    # 3. 退换货政策与窗口期校验
    allowed, policy_id, policy_msg = policy.check_return_eligibility(
        category=order.category,
        reason_type=reason_type,
        delivered_on=order.delivered_on,
        today=eff_today,
    )
    if not allowed:
        return _deny(order_id, user_id, "blocked", f"不符合政策（{policy_id}）：{policy_msg}")

    # 4. 金额合法性与可退余额上限校验
    if isinstance(refund_cents, bool) or not isinstance(refund_cents, int) or refund_cents <= 0:
        return _deny(order_id, user_id, "blocked", "退款金额必须是大于 0 的整数（分）")
    if refund_cents > order.refundable_cents:
        return _deny(
            order_id,
            user_id,
            "blocked",
            f"申请退款 {refund_cents} 分超过可退余额 {order.refundable_cents} 分",
        )

    # 5. 小额自动放行 / 大额一次性审批令牌校验
    gate = refund_plugin.check_input(
        {
            "order_id": order.order_id,
            "refund_cents": refund_cents,
            "db_path": db_path,
            "confirm_token": confirm_token,
        }
    )
    if not gate["passed"]:
        status = "pending_human" if gate["need_human"] else "blocked"
        return _deny(
            order.order_id,
            user_id,
            status,
            gate["reason"],
            facts={"refundable_cents": order.refundable_cents, "policy_id": policy_id},
        )

    # 6. 原子写入幂等退款流水
    with closing(sqlite3.connect(db_path)) as conn:
        try:
            conn.execute(
                "INSERT INTO refund_ledger (idempotency_key, order_id, refund_cents) VALUES (?, ?, ?)",
                (cleaned_key, order.order_id, refund_cents),
            )
            conn.commit()
        except sqlite3.IntegrityError:
            return _deny(order.order_id, user_id, "blocked", "重复退款请求，已按幂等键拦截")

    raw = refund_plugin.execute({"order_id": order.order_id, "refund_cents": refund_cents})
    reply, redacted = refund_plugin.filter_output(raw)
    safe_reply, stripped = handoff.sanitize_customer_reply(reply)
    return {
        "status": "done",
        "public_reply": safe_reply,
        "policy_id": policy_id,
        "redacted_fields": redacted + stripped,
        "ticket": None,
    }


def _deny(
    order_id: str,
    user_id: str,
    status: str,
    reason: str,
    facts: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    prefix = "需要人工客服处理：" if status == "pending_human" else "已拦截："
    safe_reply, _ = handoff.sanitize_customer_reply(f"{prefix}{reason}")
    return {
        "status": status,
        "public_reply": safe_reply,
        "redacted_fields": [],
        "ticket": handoff.build_handoff_ticket(
            order_id=order_id,
            user_id=user_id,
            status=status,
            reason=reason,
            facts=facts,
        ),
    }
