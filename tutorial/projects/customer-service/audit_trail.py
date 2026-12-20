"""客服 Agent 防篡改审计链（SQLite + SHA-256，独立于生产仓库）。"""

from __future__ import annotations

import hashlib
import sqlite3
from contextlib import closing
from pathlib import Path
from typing import Tuple

GENESIS_HASH = "0" * 64


def _hash_entry(prev_hash: str, user_id: str, action: str, status: str, detail: str) -> str:
    raw = f"{prev_hash}|{user_id}|{action}|{status}|{detail}".encode("utf-8")
    return hashlib.sha256(raw).hexdigest()


def init_audit(db_path: Path | str) -> None:
    with closing(sqlite3.connect(db_path)) as conn:
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS cs_audit_log (
                seq INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id TEXT NOT NULL,
                action TEXT NOT NULL,
                status TEXT NOT NULL,
                detail TEXT NOT NULL,
                prev_hash TEXT NOT NULL,
                entry_hash TEXT NOT NULL
            )
            """
        )
        conn.commit()


def record_audit(db_path: Path | str, user_id: str, action: str, status: str, detail: str) -> str:
    init_audit(db_path)
    with closing(sqlite3.connect(db_path)) as conn:
        last = conn.execute("SELECT entry_hash FROM cs_audit_log ORDER BY seq DESC LIMIT 1").fetchone()
        prev_hash = last[0] if last else GENESIS_HASH
        entry_hash = _hash_entry(prev_hash, user_id, action, status, detail)
        conn.execute(
            "INSERT INTO cs_audit_log (user_id, action, status, detail, prev_hash, entry_hash) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            (user_id, action, status, detail, prev_hash, entry_hash),
        )
        conn.commit()
    return entry_hash


def verify_audit(db_path: Path | str) -> Tuple[bool, int]:
    init_audit(db_path)
    with closing(sqlite3.connect(db_path)) as conn:
        rows = conn.execute(
            "SELECT user_id, action, status, detail, prev_hash, entry_hash FROM cs_audit_log ORDER BY seq ASC"
        ).fetchall()
    expected = GENESIS_HASH
    for user_id, action, status, detail, prev_hash, entry_hash in rows:
        if prev_hash != expected or _hash_entry(prev_hash, user_id, action, status, detail) != entry_hash:
            return False, len(rows)
        expected = entry_hash
    return True, len(rows)
