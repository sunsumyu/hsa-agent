"""客服 Agent 持久化 SQLite 订单适配器、工单库与会话记忆（独立于生产仓库）。"""

from __future__ import annotations

import json
import sqlite3
from contextlib import closing
from datetime import date, timedelta
from pathlib import Path
from typing import Any, Dict, List, Optional

from orders import OrderRecord


def init_cs_db(db_path: Path | str) -> None:
    """初始化客服 Agent 全套持久化表：订单、工单、多轮会话。"""
    with closing(sqlite3.connect(db_path)) as conn:
        conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS cs_orders (
                order_id TEXT PRIMARY KEY,
                user_id TEXT NOT NULL,
                status TEXT NOT NULL,
                category TEXT NOT NULL,
                paid_cents INTEGER NOT NULL,
                refunded_cents INTEGER NOT NULL DEFAULT 0,
                delivered_on TEXT,
                logistics_note TEXT NOT NULL DEFAULT ''
            );
            CREATE TABLE IF NOT EXISTS cs_tickets (
                ticket_id INTEGER PRIMARY KEY AUTOINCREMENT,
                order_id TEXT NOT NULL,
                user_id TEXT NOT NULL,
                status TEXT NOT NULL,
                reason TEXT NOT NULL,
                facts_json TEXT NOT NULL DEFAULT '{}',
                suggested_action TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS cs_sessions (
                session_id TEXT PRIMARY KEY,
                user_id TEXT NOT NULL,
                last_order_id TEXT NOT NULL DEFAULT '',
                history_json TEXT NOT NULL DEFAULT '[]'
            );
            """
        )
        conn.commit()


class SQLiteOrderAdapter:
    """满足 OrderPort 协议的持久化订单适配器，并支持原子扣减可退余额。"""

    def __init__(self, db_path: Path | str) -> None:
        self.db_path = Path(db_path)
        init_cs_db(self.db_path)

    def upsert_order(self, rec: OrderRecord) -> None:
        with closing(sqlite3.connect(self.db_path)) as conn:
            conn.execute(
                """
                INSERT INTO cs_orders
                    (order_id, user_id, status, category, paid_cents, refunded_cents, delivered_on, logistics_note)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(order_id) DO UPDATE SET
                    status=excluded.status,
                    category=excluded.category,
                    paid_cents=excluded.paid_cents,
                    refunded_cents=excluded.refunded_cents,
                    delivered_on=excluded.delivered_on,
                    logistics_note=excluded.logistics_note
                """,
                (
                    rec.order_id,
                    rec.user_id,
                    rec.status,
                    rec.category,
                    rec.paid_cents,
                    rec.refunded_cents,
                    rec.delivered_on.isoformat() if rec.delivered_on else None,
                    rec.logistics_note,
                ),
            )
            conn.commit()

    def seed_demo_orders(self, *, today: Optional[date] = None) -> None:
        ref = today or date.today()
        demos = [
            OrderRecord("ORD-1001", "u1", "delivered", "standard", 30000, 0, ref - timedelta(days=2), "已签收（快递员：王师傅）"),
            OrderRecord("ORD-1002", "u1", "delivered", "standard", 90000, 10000, ref - timedelta(days=2), "已签收（已部分退款 100 元）"),
            OrderRecord("ORD-1003", "u1", "delivered", "standard", 20000, 0, ref - timedelta(days=25), "已签收超过 7 天"),
            OrderRecord("ORD-1004", "u1", "delivered", "perishable", 15000, 0, ref - timedelta(days=1), "冷链已签收"),
            OrderRecord("ORD-2001", "u2", "shipped", "standard", 50000, 0, None, "运输中：预计明日到达"),
        ]
        for rec in demos:
            self.upsert_order(rec)

    def get_order_for_user(self, order_id: str, user_id: str) -> OrderRecord:
        cleaned_oid = (order_id or "").strip()
        cleaned_uid = (user_id or "").strip()
        if not cleaned_oid or not cleaned_uid:
            raise PermissionError("缺少订单号或用户身份")
        with closing(sqlite3.connect(self.db_path)) as conn:
            row = conn.execute(
                "SELECT order_id, user_id, status, category, paid_cents, refunded_cents, delivered_on, logistics_note "
                "FROM cs_orders WHERE order_id = ?",
                (cleaned_oid,),
            ).fetchone()
        if row is None:
            raise LookupError(f"未找到订单: {cleaned_oid}")
        if row[1] != cleaned_uid:
            raise PermissionError(f"无权访问订单: {cleaned_oid}")
        return OrderRecord(
            order_id=row[0],
            user_id=row[1],
            status=row[2],
            category=row[3],
            paid_cents=int(row[4]),
            refunded_cents=int(row[5]),
            delivered_on=date.fromisoformat(row[6]) if row[6] else None,
            logistics_note=row[7],
        )

    def apply_refund(self, order_id: str, user_id: str, refund_cents: int) -> bool:
        """原子扣减订单可退余额，防止并发超退。"""
        with closing(sqlite3.connect(self.db_path)) as conn:
            cur = conn.execute(
                """
                UPDATE cs_orders
                SET refunded_cents = refunded_cents + ?
                WHERE order_id = ? AND user_id = ? AND (paid_cents - refunded_cents) >= ?
                """,
                (refund_cents, order_id, user_id, refund_cents),
            )
            conn.commit()
            return cur.rowcount == 1


class TicketStore:
    """持久化转人工工单存储。"""

    def __init__(self, db_path: Path | str) -> None:
        self.db_path = Path(db_path)
        init_cs_db(self.db_path)

    def save_ticket(self, ticket: Dict[str, Any]) -> int:
        with closing(sqlite3.connect(self.db_path)) as conn:
            cur = conn.execute(
                """
                INSERT INTO cs_tickets (order_id, user_id, status, reason, facts_json, suggested_action)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (
                    str(ticket.get("order_id") or ""),
                    str(ticket.get("user_id") or ""),
                    str(ticket.get("status") or ""),
                    str(ticket.get("reason") or ""),
                    json.dumps(ticket.get("facts") or {}, ensure_ascii=False),
                    str(ticket.get("suggested_action") or ""),
                ),
            )
            conn.commit()
            return int(cur.lastrowid)

    def list_tickets(self, *, user_id: Optional[str] = None) -> List[Dict[str, Any]]:
        with closing(sqlite3.connect(self.db_path)) as conn:
            if user_id:
                rows = conn.execute(
                    "SELECT ticket_id, order_id, user_id, status, reason, facts_json, suggested_action "
                    "FROM cs_tickets WHERE user_id = ? ORDER BY ticket_id ASC",
                    (user_id,),
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT ticket_id, order_id, user_id, status, reason, facts_json, suggested_action "
                    "FROM cs_tickets ORDER BY ticket_id ASC"
                ).fetchall()
        return [
            {
                "ticket_id": r[0],
                "order_id": r[1],
                "user_id": r[2],
                "status": r[3],
                "reason": r[4],
                "facts": json.loads(r[5]),
                "suggested_action": r[6],
            }
            for r in rows
        ]


class SessionStore:
    """持久化多轮会话记忆（记录用户隔离的 last_order_id 与历史轮次）。"""

    def __init__(self, db_path: Path | str) -> None:
        self.db_path = Path(db_path)
        init_cs_db(self.db_path)

    def load(self, session_id: str, user_id: str) -> Dict[str, Any]:
        with closing(sqlite3.connect(self.db_path)) as conn:
            row = conn.execute(
                "SELECT user_id, last_order_id, history_json FROM cs_sessions WHERE session_id = ?",
                (session_id,),
            ).fetchone()
        if row is None:
            return {"session_id": session_id, "user_id": user_id, "last_order_id": "", "history": []}
        if row[0] != user_id:
            raise PermissionError("无权访问其他用户的会话")
        return {
            "session_id": session_id,
            "user_id": user_id,
            "last_order_id": row[1],
            "history": json.loads(row[2]),
        }

    def save(self, session_id: str, user_id: str, last_order_id: str, history: List[Dict[str, str]]) -> None:
        trimmed = history[-12:]
        with closing(sqlite3.connect(self.db_path)) as conn:
            conn.execute(
                """
                INSERT INTO cs_sessions (session_id, user_id, last_order_id, history_json)
                VALUES (?, ?, ?, ?)
                ON CONFLICT(session_id) DO UPDATE SET
                    last_order_id=excluded.last_order_id,
                    history_json=excluded.history_json
                WHERE cs_sessions.user_id = excluded.user_id
                """,
                (session_id, user_id, last_order_id, json.dumps(trimmed, ensure_ascii=False)),
            )
            conn.commit()
