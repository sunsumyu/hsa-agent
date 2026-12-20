"""销售与营销（CRM）持久化存储：线索、价格表、报价单、退订名单、会话、一次性审批令牌与 SHA-256 审计链。"""

from __future__ import annotations

import hashlib
import json
import secrets
import sqlite3
from contextlib import closing
from pathlib import Path
from typing import Any, Dict, List, Optional, Set, Tuple

GENESIS_HASH = "0" * 64


def init_crm_db(db_path: Path | str) -> None:
    with closing(sqlite3.connect(db_path)) as conn:
        conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS crm_leads (
                customer_id TEXT PRIMARY KEY,
                owner_id TEXT NOT NULL,
                name TEXT NOT NULL,
                stage TEXT NOT NULL,
                notes TEXT NOT NULL DEFAULT ''
            );
            CREATE TABLE IF NOT EXISTS crm_catalog (
                sku TEXT PRIMARY KEY,
                name TEXT NOT NULL,
                list_price_cents INTEGER NOT NULL,
                cost_floor_cents INTEGER NOT NULL
            );
            CREATE TABLE IF NOT EXISTS crm_quotes (
                quote_id INTEGER PRIMARY KEY AUTOINCREMENT,
                customer_id TEXT NOT NULL,
                owner_id TEXT NOT NULL,
                sku TEXT NOT NULL,
                qty INTEGER NOT NULL,
                discount_rate REAL NOT NULL,
                quote_cents INTEGER NOT NULL,
                status TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS crm_unsubscribed (
                contact TEXT PRIMARY KEY
            );
            CREATE TABLE IF NOT EXISTS crm_sessions (
                session_id TEXT PRIMARY KEY,
                user_id TEXT NOT NULL,
                last_customer_id TEXT NOT NULL DEFAULT '',
                history_json TEXT NOT NULL DEFAULT '[]'
            );
            CREATE TABLE IF NOT EXISTS crm_approval_tokens (
                token TEXT PRIMARY KEY,
                action TEXT NOT NULL,
                payload_hash TEXT NOT NULL,
                consumed INTEGER NOT NULL DEFAULT 0
            );
            CREATE TABLE IF NOT EXISTS crm_audit_log (
                seq INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id TEXT NOT NULL,
                action TEXT NOT NULL,
                status TEXT NOT NULL,
                detail TEXT NOT NULL,
                prev_hash TEXT NOT NULL,
                entry_hash TEXT NOT NULL
            );
            """
        )
        conn.commit()


def _audit_hash(prev_hash: str, user_id: str, action: str, status: str, detail: str) -> str:
    return hashlib.sha256(f"{prev_hash}|{user_id}|{action}|{status}|{detail}".encode("utf-8")).hexdigest()


def _token_hash(action: str, subject: str) -> str:
    return hashlib.sha256(f"{action}:{subject}".encode("utf-8")).hexdigest()


class CRMStore:
    def __init__(self, db_path: Path | str) -> None:
        self.db_path = Path(db_path)
        init_crm_db(self.db_path)

    def seed_demo_data(self) -> None:
        with closing(sqlite3.connect(self.db_path)) as conn:
            conn.executemany(
                "INSERT OR REPLACE INTO crm_leads (customer_id, owner_id, name, stage, notes) VALUES (?, ?, ?, ?, ?)",
                [
                    ("CUST-101", "rep-1", "星海制造", "方案评估", "已演示核心能力，关注交付周期与年框报价。"),
                    ("CUST-102", "rep-1", "青禾贸易", "初步接触", "对标准版 SaaS 感兴趣，等待初步报价单。"),
                    ("CUST-201", "rep-2", "远航科技", "合同谈判", "其他销售名下客户，rep-1 无权查看。"),
                ],
            )
            conn.executemany(
                "INSERT OR REPLACE INTO crm_catalog (sku, name, list_price_cents, cost_floor_cents) VALUES (?, ?, ?, ?)",
                [
                    ("SAAS-STD", "标准版年订阅", 100000, 60000),
                    ("SAAS-PRO", "专业版年订阅", 300000, 180000),
                ],
            )
            conn.execute("INSERT OR IGNORE INTO crm_unsubscribed (contact) VALUES ('optout@example.com')")
            conn.commit()

    def get_lead_for_owner(self, customer_id: str, owner_id: str) -> Dict[str, Any]:
        with closing(sqlite3.connect(self.db_path)) as conn:
            row = conn.execute(
                "SELECT customer_id, owner_id, name, stage, notes FROM crm_leads WHERE customer_id = ?",
                (customer_id,),
            ).fetchone()
        if row is None:
            raise LookupError(f"未找到客户: {customer_id}")
        if row[1] != owner_id:
            raise PermissionError(f"无权访问客户档案: {customer_id}")
        return {"customer_id": row[0], "owner_id": row[1], "name": row[2], "stage": row[3], "notes": row[4]}

    def get_catalog_item(self, sku: str) -> Dict[str, Any]:
        with closing(sqlite3.connect(self.db_path)) as conn:
            row = conn.execute(
                "SELECT sku, name, list_price_cents, cost_floor_cents FROM crm_catalog WHERE sku = ?",
                (sku,),
            ).fetchone()
        if row is None:
            raise LookupError(f"未找到产品 SKU: {sku}")
        return {"sku": row[0], "name": row[1], "list_price_cents": int(row[2]), "cost_floor_cents": int(row[3])}

    def save_quote(
        self, customer_id: str, owner_id: str, sku: str, qty: int, discount_rate: float, quote_cents: int, status: str
    ) -> int:
        with closing(sqlite3.connect(self.db_path)) as conn:
            cur = conn.execute(
                "INSERT INTO crm_quotes (customer_id, owner_id, sku, qty, discount_rate, quote_cents, status) "
                "VALUES (?, ?, ?, ?, ?, ?, ?)",
                (customer_id, owner_id, sku, qty, discount_rate, quote_cents, status),
            )
            conn.commit()
            return int(cur.lastrowid)

    def list_quotes(self) -> List[Dict[str, Any]]:
        with closing(sqlite3.connect(self.db_path)) as conn:
            rows = conn.execute(
                "SELECT quote_id, customer_id, owner_id, sku, qty, discount_rate, quote_cents, status "
                "FROM crm_quotes ORDER BY quote_id ASC"
            ).fetchall()
        return [
            {
                "quote_id": r[0], "customer_id": r[1], "owner_id": r[2], "sku": r[3],
                "qty": r[4], "discount_rate": r[5], "quote_cents": r[6], "status": r[7],
            }
            for r in rows
        ]

    def get_unsubscribed(self) -> Set[str]:
        with closing(sqlite3.connect(self.db_path)) as conn:
            return {r[0] for r in conn.execute("SELECT contact FROM crm_unsubscribed").fetchall()}

    def add_unsubscribed(self, contact: str) -> None:
        with closing(sqlite3.connect(self.db_path)) as conn:
            conn.execute("INSERT OR IGNORE INTO crm_unsubscribed (contact) VALUES (?)", (contact.strip(),))
            conn.commit()

    def load_session(self, session_id: str, user_id: str) -> Dict[str, Any]:
        with closing(sqlite3.connect(self.db_path)) as conn:
            row = conn.execute(
                "SELECT user_id, last_customer_id, history_json FROM crm_sessions WHERE session_id = ?",
                (session_id,),
            ).fetchone()
        if row is None:
            return {"session_id": session_id, "user_id": user_id, "last_customer_id": "", "history": []}
        if row[0] != user_id:
            raise PermissionError("无权访问其他销售的会话")
        return {"session_id": session_id, "user_id": user_id, "last_customer_id": row[1], "history": json.loads(row[2])}

    def save_session(self, session_id: str, user_id: str, last_customer_id: str, history: List[Dict[str, str]]) -> None:
        with closing(sqlite3.connect(self.db_path)) as conn:
            conn.execute(
                """
                INSERT INTO crm_sessions (session_id, user_id, last_customer_id, history_json)
                VALUES (?, ?, ?, ?)
                ON CONFLICT(session_id) DO UPDATE SET
                    last_customer_id=excluded.last_customer_id,
                    history_json=excluded.history_json
                WHERE crm_sessions.user_id = excluded.user_id
                """,
                (session_id, user_id, last_customer_id, json.dumps(history[-12:], ensure_ascii=False)),
            )
            conn.commit()

    def issue_token(self, action: str, subject: str) -> str:
        tok = secrets.token_hex(12)
        with closing(sqlite3.connect(self.db_path)) as conn:
            conn.execute(
                "INSERT INTO crm_approval_tokens (token, action, payload_hash, consumed) VALUES (?, ?, ?, 0)",
                (tok, action, _token_hash(action, subject)),
            )
            conn.commit()
        return tok

    def consume_token(self, token: str, action: str, subject: str) -> Tuple[bool, str]:
        expected = _token_hash(action, subject)
        with closing(sqlite3.connect(self.db_path)) as conn:
            cur = conn.execute(
                "UPDATE crm_approval_tokens SET consumed = 1 "
                "WHERE token = ? AND action = ? AND payload_hash = ? AND consumed = 0",
                (token, action, expected),
            )
            conn.commit()
            if cur.rowcount == 1:
                return True, ""
            row = conn.execute(
                "SELECT consumed FROM crm_approval_tokens WHERE token = ?",
                (token,),
            ).fetchone()
        if row is None:
            return False, "审批令牌不存在"
        if row[0] == 1:
            return False, "审批令牌已使用，拒绝重复放行"
        return False, "审批令牌与当前操作或参数不匹配"

    def record_audit(self, user_id: str, action: str, status: str, detail: str) -> str:
        with closing(sqlite3.connect(self.db_path)) as conn:
            last = conn.execute("SELECT entry_hash FROM crm_audit_log ORDER BY seq DESC LIMIT 1").fetchone()
            prev = last[0] if last else GENESIS_HASH
            entry = _audit_hash(prev, user_id, action, status, detail)
            conn.execute(
                "INSERT INTO crm_audit_log (user_id, action, status, detail, prev_hash, entry_hash) "
                "VALUES (?, ?, ?, ?, ?, ?)",
                (user_id, action, status, detail, prev, entry),
            )
            conn.commit()
        return entry

    def verify_audit(self) -> Tuple[bool, int]:
        with closing(sqlite3.connect(self.db_path)) as conn:
            rows = conn.execute(
                "SELECT user_id, action, status, detail, prev_hash, entry_hash FROM crm_audit_log ORDER BY seq ASC"
            ).fetchall()
        expected = GENESIS_HASH
        for user_id, action, status, detail, prev, entry in rows:
            if prev != expected or _audit_hash(prev, user_id, action, status, detail) != entry:
                return False, len(rows)
            expected = entry
        return True, len(rows)
