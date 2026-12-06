"""
app/core/memory/session_backends.py
===================================
Pluggable relational persistence backends for SessionStore:
- SQLiteSessionBackend (default embedded storage, idempotent column migration)
- PostgresSessionBackend (shared multi-pod storage with injectable connection factory)
- create_session_backend() factory with automatic failover to SQLite when psycopg/DB is down
"""

from __future__ import annotations

import os
import sqlite3
from typing import Any, Callable, Optional

from loguru import logger

from app.core.memory.session_sql_base import (
    _BaseSQLSessionBackend,
    extract_count,
)


class SQLiteSessionBackend(_BaseSQLSessionBackend):
    """Embedded SQLite backend with idempotent schema migration."""

    backend_name = "sqlite"
    _p = "?"
    _insert_ignore_prefix = "INSERT OR IGNORE"
    _insert_ignore_suffix = ""

    def __init__(self, db_path: str = "data/history/sessions.db"):
        self.db_path = db_path
        parent = os.path.dirname(os.path.abspath(self.db_path))
        if parent:
            os.makedirs(parent, exist_ok=True)
        self.init_schema()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.db_path)
        conn.row_factory = sqlite3.Row
        return conn

    def init_schema(self) -> None:
        with self._connect() as conn:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS chat_sessions (
                    session_id TEXT PRIMARY KEY,
                    tenant_id TEXT NOT NULL DEFAULT 'default',
                    user_id TEXT NOT NULL DEFAULT 'default',
                    domain TEXT NOT NULL DEFAULT 'audit',
                    title TEXT NOT NULL,
                    title_source TEXT NOT NULL DEFAULT 'fallback',
                    last_message_preview TEXT NOT NULL DEFAULT '',
                    message_count INTEGER NOT NULL DEFAULT 0,
                    pinned INTEGER NOT NULL DEFAULT 0,
                    archived INTEGER NOT NULL DEFAULT 0,
                    is_test INTEGER NOT NULL DEFAULT 0,
                    parent_session_id TEXT DEFAULT NULL,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                )
                """
            )
            cols = {row[1] for row in conn.execute("PRAGMA table_info(chat_sessions)").fetchall()}
            if "user_id" not in cols:
                conn.execute("ALTER TABLE chat_sessions ADD COLUMN user_id TEXT NOT NULL DEFAULT 'default'")
            if "parent_session_id" not in cols:
                conn.execute("ALTER TABLE chat_sessions ADD COLUMN parent_session_id TEXT DEFAULT NULL")
            if "is_test" not in cols:
                conn.execute("ALTER TABLE chat_sessions ADD COLUMN is_test INTEGER NOT NULL DEFAULT 0")
                conn.execute(
                    """
                    UPDATE chat_sessions SET is_test = 1
                    WHERE is_test = 0 AND (
                        session_id LIKE 'test%'
                        OR session_id LIKE 'sess-%'
                        OR session_id LIKE 'sess\\_%' ESCAPE '\\'
                        OR session_id LIKE 'legal-direct-%'
                        OR session_id LIKE 'legal-degraded-%'
                        OR session_id = 't1'
                    )
                    """
                )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS session_organizers (
                    session_id TEXT PRIMARY KEY,
                    source_message_count INTEGER NOT NULL DEFAULT 0,
                    mode TEXT NOT NULL DEFAULT 'heuristic',
                    topics_json TEXT NOT NULL DEFAULT '[]',
                    noise_turns_json TEXT NOT NULL DEFAULT '[]',
                    updated_at TEXT NOT NULL
                )
                """
            )
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_sessions_tenant_user_sort "
                "ON chat_sessions(tenant_id, user_id, archived, pinned, updated_at)"
            )
            conn.execute("CREATE INDEX IF NOT EXISTS idx_sessions_is_test ON chat_sessions(is_test)")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_sessions_domain ON chat_sessions(domain)")
            conn.commit()


class PostgresSessionBackend(_BaseSQLSessionBackend):
    """Shared PostgreSQL backend for multi-instance session isolation."""

    backend_name = "postgres"
    _p = "%s"
    _insert_ignore_prefix = "INSERT"
    _insert_ignore_suffix = " ON CONFLICT (session_id) DO NOTHING"

    def __init__(
        self,
        conn_string: Optional[str] = None,
        connection_factory: Optional[Callable[[], Any]] = None,
        auto_init: bool = True,
    ):
        self.conn_string = (
            conn_string
            or os.getenv("SESSION_POSTGRES_URI")
            or os.getenv("POSTGRES_URI")
            or "postgresql://audit_admin:audit_secret@localhost:5432/hsa_main"
        )
        self._connection_factory = connection_factory
        if auto_init:
            self.init_schema()

    def _connect(self) -> Any:
        if self._connection_factory is not None:
            return self._connection_factory()
        import psycopg
        from psycopg.rows import dict_row

        return psycopg.connect(self.conn_string, row_factory=dict_row, autocommit=False)

    def ping(self) -> bool:
        with self._connect() as conn:
            cur = conn.cursor()
            cur.execute("SELECT 1 AS cnt")
            return extract_count(cur.fetchone()) == 1

    def init_schema(self) -> None:
        with self._connect() as conn:
            cur = conn.cursor()
            cur.execute(
                """
                CREATE TABLE IF NOT EXISTS chat_sessions (
                    session_id TEXT PRIMARY KEY,
                    tenant_id TEXT NOT NULL DEFAULT 'default',
                    user_id TEXT NOT NULL DEFAULT 'default',
                    domain TEXT NOT NULL DEFAULT 'audit',
                    title TEXT NOT NULL,
                    title_source TEXT NOT NULL DEFAULT 'fallback',
                    last_message_preview TEXT NOT NULL DEFAULT '',
                    message_count INTEGER NOT NULL DEFAULT 0,
                    pinned INTEGER NOT NULL DEFAULT 0,
                    archived INTEGER NOT NULL DEFAULT 0,
                    is_test INTEGER NOT NULL DEFAULT 0,
                    parent_session_id TEXT DEFAULT NULL,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                )
                """
            )
            cur.execute("ALTER TABLE chat_sessions ADD COLUMN IF NOT EXISTS user_id TEXT NOT NULL DEFAULT 'default'")
            cur.execute("ALTER TABLE chat_sessions ADD COLUMN IF NOT EXISTS parent_session_id TEXT DEFAULT NULL")
            cur.execute("ALTER TABLE chat_sessions ADD COLUMN IF NOT EXISTS is_test INTEGER NOT NULL DEFAULT 0")
            cur.execute(
                """
                CREATE TABLE IF NOT EXISTS session_organizers (
                    session_id TEXT PRIMARY KEY,
                    source_message_count INTEGER NOT NULL DEFAULT 0,
                    mode TEXT NOT NULL DEFAULT 'heuristic',
                    topics_json TEXT NOT NULL DEFAULT '[]',
                    noise_turns_json TEXT NOT NULL DEFAULT '[]',
                    updated_at TEXT NOT NULL
                )
                """
            )
            cur.execute(
                "CREATE INDEX IF NOT EXISTS idx_sessions_tenant_user_sort "
                "ON chat_sessions(tenant_id, user_id, archived, pinned, updated_at)"
            )
            cur.execute("CREATE INDEX IF NOT EXISTS idx_sessions_domain ON chat_sessions(domain)")
            conn.commit()


SessionBackend = _BaseSQLSessionBackend


def create_session_backend(
    backend: Optional[str] = None,
    *,
    db_path: str = "data/history/sessions.db",
    postgres_uri: Optional[str] = None,
) -> SessionBackend:
    """Create configured session backend with graceful PostgreSQL->SQLite failover."""
    choice = (backend or os.getenv("SESSION_STORE_BACKEND", "sqlite")).strip().lower()
    if choice == "postgres":
        try:
            pg = PostgresSessionBackend(conn_string=postgres_uri, auto_init=True)
            if pg.ping():
                return pg
        except Exception as exc:
            logger.warning(f"⚠️ [SessionStore] PostgreSQL 后端不可用，自动降级至 SQLite ({db_path}): {exc}")
    return SQLiteSessionBackend(db_path=db_path)
