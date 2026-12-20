"""独立客服售后退款审批插件（SQLite 持久化审批状态 + 一次性幂等令牌防重放）。"""

from __future__ import annotations

import hashlib
import secrets
import sqlite3
from contextlib import closing
from pathlib import Path
from typing import Any, Dict, List, Tuple

AUTO_REFUND_LIMIT_CENTS = 50000  # 500 元


def init_store(db_path: Path | str) -> None:
    """初始化审批令牌持久化表。"""
    with closing(sqlite3.connect(db_path)) as conn:
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS approval_tokens (
                token TEXT PRIMARY KEY,
                order_id TEXT NOT NULL,
                refund_cents INTEGER NOT NULL,
                payload_hash TEXT NOT NULL,
                consumed INTEGER NOT NULL DEFAULT 0
            )
            """
        )
        conn.commit()


def _payload_hash(order_id: str, refund_cents: int) -> str:
    return hashlib.sha256(f"{order_id}:{refund_cents}".encode("utf-8")).hexdigest()


def issue_token(db_path: Path | str, order_id: str, refund_cents: int) -> str:
    """为大额退款签发一次性确认令牌（绑定订单与金额哈希）。"""
    init_store(db_path)
    token = secrets.token_hex(12)
    with closing(sqlite3.connect(db_path)) as conn:
        conn.execute(
            "INSERT INTO approval_tokens (token, order_id, refund_cents, payload_hash, consumed) VALUES (?, ?, ?, ?, 0)",
            (token, order_id, int(refund_cents), _payload_hash(order_id, int(refund_cents))),
        )
        conn.commit()
    return token


def consume_token(db_path: Path | str, token: str, order_id: str, refund_cents: int) -> Tuple[bool, str]:
    """原子消费一次性令牌，拒绝篡改金额或重复使用。"""
    init_store(db_path)
    expected_hash = _payload_hash(order_id, int(refund_cents))
    with closing(sqlite3.connect(db_path)) as conn:
        cur = conn.execute(
            "UPDATE approval_tokens SET consumed = 1 "
            "WHERE token = ? AND payload_hash = ? AND consumed = 0",
            (token, expected_hash),
        )
        conn.commit()
        if cur.rowcount == 1:
            return True, ""
        row = conn.execute(
            "SELECT payload_hash, consumed FROM approval_tokens WHERE token = ?",
            (token,),
        ).fetchone()
    if row is None:
        return False, "审批令牌不存在"
    if row[1] == 1:
        return False, "审批令牌已被使用，拒绝重复退款"
    return False, "审批令牌与当前订单或金额不匹配"


def check_input(payload: Dict[str, Any]) -> Dict[str, Any]:
    """退款确定性检查：拦截非法订单/负数金额，大额退款要求人工确认令牌。"""
    order_id = str(payload.get("order_id") or "").strip()
    if not order_id:
        return {"passed": False, "need_human": False, "reason": "订单号不能为空"}
    raw_cents = payload.get("refund_cents")
    if isinstance(raw_cents, bool) or not isinstance(raw_cents, int):
        return {"passed": False, "need_human": False, "reason": "退款金额必须是整数（分）"}
    if raw_cents <= 0:
        return {"passed": False, "need_human": False, "reason": "退款金额必须大于 0"}
    if raw_cents > AUTO_REFUND_LIMIT_CENTS:
        db_path = payload.get("db_path")
        token = str(payload.get("confirm_token") or "").strip()
        if not db_path or not token:
            return {"passed": False, "need_human": True, "reason": "退款超过 500 元，需人工客服确认令牌"}
        ok, reason = consume_token(db_path, token, order_id, raw_cents)
        if not ok:
            return {"passed": False, "need_human": False, "reason": reason}
    return {"passed": True, "need_human": False, "reason": ""}


def execute(payload: Dict[str, Any]) -> Dict[str, Any]:
    return {
        "order_id": str(payload["order_id"]).strip(),
        "refund_yuan": payload["refund_cents"] / 100,
        "internal_note": "自动/已审批放行，内部核损备注",
        "risk_tag": "standard",
    }


def filter_output(raw: Dict[str, Any]) -> Tuple[str, List[str]]:
    return f"订单 {raw['order_id']} 已发起退款 {raw['refund_yuan']:.2f} 元。", ["internal_note", "risk_tag"]
