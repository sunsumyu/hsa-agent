"""研发与 IT 运维 Agent 持久化存储：告警日志、执行记录、会话、一次性审批令牌与 SHA-256 审计链。"""

from __future__ import annotations

import hashlib
import json
import secrets
import sqlite3
from contextlib import closing
from pathlib import Path
from typing import Any, Dict, List, Tuple

GENESIS_HASH = "0" * 64


def init_ops_db(db_path: Path | str) -> None:
    with closing(sqlite3.connect(db_path)) as conn:
        conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS ops_alerts (
                alert_id TEXT PRIMARY KEY,
                service TEXT NOT NULL,
                env TEXT NOT NULL,
                severity TEXT NOT NULL,
                summary TEXT NOT NULL,
                sample_log TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS ops_executions (
                exec_id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id TEXT NOT NULL,
                env TEXT NOT NULL,
                command TEXT NOT NULL,
                status TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS ops_sessions (
                session_id TEXT PRIMARY KEY,
                user_id TEXT NOT NULL,
                last_env TEXT NOT NULL DEFAULT 'staging',
                last_service TEXT NOT NULL DEFAULT '',
                history_json TEXT NOT NULL DEFAULT '[]'
            );
            CREATE TABLE IF NOT EXISTS ops_approval_tokens (
                token TEXT PRIMARY KEY,
                payload_hash TEXT NOT NULL,
                consumed INTEGER NOT NULL DEFAULT 0
            );
            CREATE TABLE IF NOT EXISTS ops_audit_log (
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


def _token_hash(env: str, command: str) -> str:
    return hashlib.sha256(f"{env.strip().lower()}:{command.strip()}".encode("utf-8")).hexdigest()


class OpsStore:
    def __init__(self, db_path: Path | str) -> None:
        self.db_path = Path(db_path)
        init_ops_db(self.db_path)

    def seed_demo_data(self) -> None:
        with closing(sqlite3.connect(self.db_path)) as conn:
            conn.executemany(
                "INSERT OR REPLACE INTO ops_alerts (alert_id, service, env, severity, summary, sample_log) "
                "VALUES (?, ?, ?, ?, ?, ?)",
                [
                    (
                        "ALT-501", "payment-api", "prod", "HIGH",
                        "5xx 错误率在 5 分钟内升至 8.2%",
                        "ERROR timeout connecting db; api_key=leakme123 token=tok_secret99",
                    ),
                    (
                        "ALT-502", "search-svc", "staging", "MEDIUM",
                        "P95 延迟超过 1200ms",
                        "WARN slow query 1450ms; key=sk-abcdefghijkl1234",
                    ),
                ],
            )
            conn.commit()

    def get_alerts(self, service: str = "") -> List[Dict[str, Any]]:
        with closing(sqlite3.connect(self.db_path)) as conn:
            if service:
                rows = conn.execute(
                    "SELECT alert_id, service, env, severity, summary, sample_log FROM ops_alerts WHERE service = ?",
                    (service,),
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT alert_id, service, env, severity, summary, sample_log FROM ops_alerts ORDER BY alert_id ASC"
                ).fetchall()
        return [
            {"alert_id": r[0], "service": r[1], "env": r[2], "severity": r[3], "summary": r[4], "sample_log": r[5]}
            for r in rows
        ]

    def record_execution(self, user_id: str, env: str, command: str, status: str) -> int:
        with closing(sqlite3.connect(self.db_path)) as conn:
            cur = conn.execute(
                "INSERT INTO ops_executions (user_id, env, command, status) VALUES (?, ?, ?, ?)",
                (user_id, env, command, status),
            )
            conn.commit()
            return int(cur.lastrowid)

    def list_executions(self) -> List[Dict[str, Any]]:
        with closing(sqlite3.connect(self.db_path)) as conn:
            rows = conn.execute(
                "SELECT exec_id, user_id, env, command, status FROM ops_executions ORDER BY exec_id ASC"
            ).fetchall()
        return [{"exec_id": r[0], "user_id": r[1], "env": r[2], "command": r[3], "status": r[4]} for r in rows]

    def load_session(self, session_id: str, user_id: str) -> Dict[str, Any]:
        with closing(sqlite3.connect(self.db_path)) as conn:
            row = conn.execute(
                "SELECT user_id, last_env, last_service, history_json FROM ops_sessions WHERE session_id = ?",
                (session_id,),
            ).fetchone()
        if row is None:
            return {"session_id": session_id, "user_id": user_id, "last_env": "staging", "last_service": "", "history": []}
        if row[0] != user_id:
            raise PermissionError("无权访问其他工程师的排障会话")
        return {
            "session_id": session_id, "user_id": user_id, "last_env": row[1],
            "last_service": row[2], "history": json.loads(row[3]),
        }

    def save_session(
        self, session_id: str, user_id: str, last_env: str, last_service: str, history: List[Dict[str, str]]
    ) -> None:
        with closing(sqlite3.connect(self.db_path)) as conn:
            conn.execute(
                """
                INSERT INTO ops_sessions (session_id, user_id, last_env, last_service, history_json)
                VALUES (?, ?, ?, ?, ?)
                ON CONFLICT(session_id) DO UPDATE SET
                    last_env=excluded.last_env,
                    last_service=excluded.last_service,
                    history_json=excluded.history_json
                WHERE ops_sessions.user_id = excluded.user_id
                """,
                (session_id, user_id, last_env, last_service, json.dumps(history[-12:], ensure_ascii=False)),
            )
            conn.commit()

    def issue_token(self, env: str, command: str) -> str:
        tok = secrets.token_hex(12)
        with closing(sqlite3.connect(self.db_path)) as conn:
            conn.execute(
                "INSERT INTO ops_approval_tokens (token, payload_hash, consumed) VALUES (?, ?, 0)",
                (tok, _token_hash(env, command)),
            )
            conn.commit()
        return tok

    def consume_token(self, token: str, env: str, command: str) -> Tuple[bool, str]:
        expected = _token_hash(env, command)
        with closing(sqlite3.connect(self.db_path)) as conn:
            cur = conn.execute(
                "UPDATE ops_approval_tokens SET consumed = 1 WHERE token = ? AND payload_hash = ? AND consumed = 0",
                (token, expected),
            )
            conn.commit()
            if cur.rowcount == 1:
                return True, ""
            row = conn.execute("SELECT consumed FROM ops_approval_tokens WHERE token = ?", (token,)).fetchone()
        if row is None:
            return False, "审批令牌不存在"
        if row[0] == 1:
            return False, "审批令牌已使用，拒绝重复执行"
        return False, "审批令牌与当前环境或命令不匹配"

    def record_audit(self, user_id: str, action: str, status: str, detail: str) -> str:
        with closing(sqlite3.connect(self.db_path)) as conn:
            last = conn.execute("SELECT entry_hash FROM ops_audit_log ORDER BY seq DESC LIMIT 1").fetchone()
            prev = last[0] if last else GENESIS_HASH
            entry = _audit_hash(prev, user_id, action, status, detail)
            conn.execute(
                "INSERT INTO ops_audit_log (user_id, action, status, detail, prev_hash, entry_hash) "
                "VALUES (?, ?, ?, ?, ?, ?)",
                (user_id, action, status, detail, prev, entry),
            )
            conn.commit()
        return entry

    def verify_audit(self) -> Tuple[bool, int]:
        with closing(sqlite3.connect(self.db_path)) as conn:
            rows = conn.execute(
                "SELECT user_id, action, status, detail, prev_hash, entry_hash FROM ops_audit_log ORDER BY seq ASC"
            ).fetchall()
        expected = GENESIS_HASH
        for user_id, action, status, detail, prev, entry in rows:
            if prev != expected or _audit_hash(prev, user_id, action, status, detail) != entry:
                return False, len(rows)
            expected = entry
        return True, len(rows)
