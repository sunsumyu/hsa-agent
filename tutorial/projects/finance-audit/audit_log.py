"""财务对账防篡改审计日志（SQLite + SHA-256 哈希链）。"""

from __future__ import annotations

import hashlib
import sqlite3
from contextlib import closing
from pathlib import Path
from typing import Tuple

GENESIS_HASH = "0" * 64


def _compute_hash(prev_hash: str, batch_id: str, status: str, summary: str) -> str:
    payload = f"{prev_hash}|{batch_id}|{status}|{summary}".encode("utf-8")
    return hashlib.sha256(payload).hexdigest()


def init_audit_log(db_path: Path | str) -> None:
    with closing(sqlite3.connect(db_path)) as conn:
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS audit_chain (
                seq INTEGER PRIMARY KEY AUTOINCREMENT,
                batch_id TEXT NOT NULL,
                status TEXT NOT NULL,
                summary TEXT NOT NULL,
                prev_hash TEXT NOT NULL,
                entry_hash TEXT NOT NULL
            )
            """
        )
        conn.commit()


def append_audit_entry(db_path: Path | str, batch_id: str, status: str, summary: str) -> str:
    init_audit_log(db_path)
    with closing(sqlite3.connect(db_path)) as conn:
        last = conn.execute("SELECT entry_hash FROM audit_chain ORDER BY seq DESC LIMIT 1").fetchone()
        prev_hash = last[0] if last else GENESIS_HASH
        entry_hash = _compute_hash(prev_hash, batch_id, status, summary)
        conn.execute(
            "INSERT INTO audit_chain (batch_id, status, summary, prev_hash, entry_hash) VALUES (?, ?, ?, ?, ?)",
            (batch_id, status, summary, prev_hash, entry_hash),
        )
        conn.commit()
    return entry_hash


def verify_audit_chain(db_path: Path | str) -> Tuple[bool, int]:
    """逐条校验整条哈希链完整性，返回 `(is_valid, entry_count)`。"""
    init_audit_log(db_path)
    with closing(sqlite3.connect(db_path)) as conn:
        rows = conn.execute(
            "SELECT batch_id, status, summary, prev_hash, entry_hash FROM audit_chain ORDER BY seq ASC"
        ).fetchall()
    expected_prev = GENESIS_HASH
    for batch_id, status, summary, prev_hash, entry_hash in rows:
        if prev_hash != expected_prev:
            return False, len(rows)
        if _compute_hash(prev_hash, batch_id, status, summary) != entry_hash:
            return False, len(rows)
        expected_prev = entry_hash
    return True, len(rows)
