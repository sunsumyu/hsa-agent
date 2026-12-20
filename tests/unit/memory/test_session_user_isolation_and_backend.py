"""
tests/unit/memory/test_session_user_isolation_and_backend.py
==============================================================
Offline unit tests verifying:
1. Multi-user isolation (`user_id` param + `user_context` ContextVar) within same tenant
2. Cross-user session hijack protection (`PermissionError` -> HTTP 403)
3. Legacy SQLite schema migration adding `user_id` safely
4. REST API `X-User-Id` isolation across list/detail/patch/delete/backfill/organize/split
5. `PostgresSessionBackend` SQL contract (`%s`, DDL, `ON CONFLICT DO NOTHING`) backed by offline fake cursor
6. `create_session_backend` / `create_session_store` factory & PostgreSQL->SQLite failover
"""

from __future__ import annotations

import sqlite3
from typing import Any, List
from unittest.mock import patch

import pytest
from fastapi import FastAPI
from starlette.testclient import TestClient

from app.api.envelope import register_api_exception_handlers
from app.api.routes import sessions as sessions_route
from app.core.context import tenant_context, user_context
from app.core.memory.conversation_organizer import OrganizedSession, TopicCluster
from app.core.memory.history import HistoryManager
from app.core.memory.session_backfill import backfill_legacy_history
from app.core.memory.session_backends import (
    PostgresSessionBackend,
    SQLiteSessionBackend,
    create_session_backend,
)
from app.core.memory.session_store import SessionStore, create_session_store


class _FakePgCursor:
    """Translates PostgreSQL DDL/DML (%s, ADD COLUMN IF NOT EXISTS, ON CONFLICT) onto sqlite3 for offline verification."""

    def __init__(self, conn: sqlite3.Connection, log_list: List[str]):
        self._conn = conn
        self._cur = conn.cursor()
        self._log = log_list

    @property
    def rowcount(self) -> int:
        return self._cur.rowcount

    def execute(self, sql: str, params: Any = ()) -> "_FakePgCursor":
        self._log.append(sql.strip())
        normalized = sql
        if "ADD COLUMN IF NOT EXISTS" in normalized:
            col_part = normalized.split("ADD COLUMN IF NOT EXISTS", 1)[1].strip().split()[0]
            cols = {r[1] for r in self._conn.execute("PRAGMA table_info(chat_sessions)").fetchall()}
            if col_part in cols:
                return self
            normalized = normalized.replace("ADD COLUMN IF NOT EXISTS", "ADD COLUMN")
        if "ON CONFLICT (session_id) DO NOTHING" in normalized:
            normalized = normalized.replace("INSERT INTO", "INSERT OR IGNORE INTO").replace(
                "ON CONFLICT (session_id) DO NOTHING", ""
            )
        normalized = normalized.replace("%s", "?")
        self._cur.execute(normalized, tuple(params))
        return self

    def fetchone(self):
        row = self._cur.fetchone()
        return dict(row) if row is not None else None

    def fetchall(self):
        return [dict(r) for r in self._cur.fetchall()]


class _FakePgConnection:
    def __init__(self, sqlite_conn: sqlite3.Connection, log_list: List[str]):
        self._conn = sqlite_conn
        self._log = log_list

    def cursor(self) -> _FakePgCursor:
        return _FakePgCursor(self._conn, self._log)

    def commit(self) -> None:
        self._conn.commit()

    def __enter__(self) -> "_FakePgConnection":
        return self

    def __exit__(self, exc_type, exc_val, exc_tb) -> None:
        if exc_type is None:
            self._conn.commit()


@pytest.mark.asyncio
async def test_multi_user_isolation_within_same_tenant_and_hijack_guard(tmp_path):
    store = SessionStore(db_path=str(tmp_path / "sessions.db"))
    history_mgr = HistoryManager(storage_dir=str(tmp_path / "history"))

    tok_tenant = tenant_context.set("shared-tenant")
    try:
        tok_u1 = user_context.set("alice")
        try:
            store.record_turn("s-alice", "排查骨科耗材重复收费", "已发现异常 4 笔")
            history_mgr.save_turn("s-alice", "排查骨科耗材重复收费", "已发现异常 4 笔")
        finally:
            user_context.reset(tok_u1)

        tok_u2 = user_context.set("bob")
        try:
            store.record_turn("s-bob", "买卖合同违约金风险审查", "法条分析如下", domain="legal")
            assert store.list_sessions()["total"] == 1
            assert store.list_sessions()["items"][0]["session_id"] == "s-bob"
            assert store.get_session("s-alice") is None

            with pytest.raises(PermissionError, match="不属于当前用户"):
                store.record_turn("s-alice", "尝试越权追问", "禁止")
            with pytest.raises(KeyError):
                store.update_session("s-alice", title="越权改名")
            assert store.delete_session("s-alice", history_mgr=history_mgr) is False
        finally:
            user_context.reset(tok_u2)

        # Organizer & child split inherit Alice's user_id cleanly
        fake_org = type(
            "FakeOrg",
            (),
            {
                "organize": staticmethod(
                    lambda msgs, domain="audit": _async_val(
                        OrganizedSession(
                            mode="heuristic",
                            topics=[
                                TopicCluster(
                                    topic_id="t1",
                                    title="骨科耗材专项",
                                    domain="audit",
                                    summary="骨科摘要",
                                    turn_indices=[0],
                                )
                            ],
                        )
                    )
                )
            },
        )()
        await store.organize_session("s-alice", history_mgr, organizer=fake_org, user_id="alice")
        split_res = store.split_session_by_topics("s-alice", history_mgr, user_id="alice")
        child = split_res["created_sessions"][0]
        assert child["user_id"] == "alice"
        assert store.get_session(child["session_id"], user_id="bob") is None
        assert store.get_session(child["session_id"], user_id="alice") is not None
    finally:
        tenant_context.reset(tok_tenant)


async def _async_val(val):
    return val


def test_sqlite_legacy_schema_migrates_user_id_column(tmp_path):
    legacy_db = tmp_path / "legacy_sessions.db"
    with sqlite3.connect(legacy_db) as conn:
        conn.execute(
            """
            CREATE TABLE chat_sessions (
                session_id TEXT PRIMARY KEY,
                tenant_id TEXT NOT NULL DEFAULT 'default',
                domain TEXT NOT NULL DEFAULT 'audit',
                title TEXT NOT NULL,
                title_source TEXT NOT NULL DEFAULT 'fallback',
                last_message_preview TEXT NOT NULL DEFAULT '',
                message_count INTEGER NOT NULL DEFAULT 0,
                pinned INTEGER NOT NULL DEFAULT 0,
                archived INTEGER NOT NULL DEFAULT 0,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            )
            """
        )
        conn.execute(
            "INSERT INTO chat_sessions (session_id, title, created_at, updated_at) "
            "VALUES ('old_1', '旧库标题', '2026-01-01T00:00:00Z', '2026-01-01T00:00:00Z')"
        )
        conn.commit()

    store = SessionStore(db_path=str(legacy_db))
    row = store.get_session("old_1")
    assert row is not None
    assert row["user_id"] == "default"
    assert row["parent_session_id"] is None


def test_rest_api_x_user_id_isolation_and_backfill(tmp_path, monkeypatch):
    store = SessionStore(db_path=str(tmp_path / "sessions.db"))
    history_mgr = HistoryManager(storage_dir=str(tmp_path / "history"))
    history_mgr.save_turn("legacy_u1", "排查麻醉超量收费明细", "核查完毕")

    app = FastAPI()
    register_api_exception_handlers(app)
    app.include_router(sessions_route.router)
    # DELETE /agent/sessions/{id} 受 require_human_confirm 保护；此处验证跨用户 404 隔离契约，放行该依赖
    del_route = next(r for r in sessions_route.router.routes if getattr(r, "methods", None) and "DELETE" in r.methods and "{session_id}" in r.path)

    async def _allow_human_confirm():
        return None

    app.dependency_overrides[del_route.dependencies[0].dependency] = _allow_human_confirm
    monkeypatch.setattr(sessions_route, "session_store", store)
    monkeypatch.setattr(sessions_route, "history_manager", history_mgr)
    client = TestClient(app, raise_server_exceptions=False)

    resp_bf = client.post("/agent/sessions/backfill", headers={"X-User-Id": "user-a"})
    assert resp_bf.status_code == 200
    assert resp_bf.json()["data"]["imported"] == 1

    assert client.get("/agent/sessions", headers={"X-User-Id": "user-a"}).json()["data"]["total"] == 1
    assert client.get("/agent/sessions", headers={"X-User-Id": "user-b"}).json()["data"]["total"] == 0
    assert client.get("/agent/sessions/legacy_u1", headers={"X-User-Id": "user-b"}).status_code == 404
    assert client.patch("/agent/sessions/legacy_u1", json={"title": "越权"}, headers={"X-User-Id": "user-b"}).status_code == 404
    assert client.delete("/agent/sessions/legacy_u1", headers={"X-User-Id": "user-b"}).status_code == 404

    store.record_turn("s-shared-id", "我的对话", "回复", user_id="user-a")
    with pytest.raises(PermissionError):
        store.record_turn("s-shared-id", "强行写入", "回复", user_id="user-b")


def test_postgres_backend_sql_contract_and_failover(tmp_path, monkeypatch):
    sqlite_mem = sqlite3.connect(":memory:")
    sqlite_mem.row_factory = sqlite3.Row
    sql_logs: List[str] = []

    pg_backend = PostgresSessionBackend(
        conn_string="postgresql://mock:mock@localhost:5432/hsa",
        connection_factory=lambda: _FakePgConnection(sqlite_mem, sql_logs),
        auto_init=True,
    )
    assert pg_backend.ping() is True
    assert any("ADD COLUMN IF NOT EXISTS user_id" in q for q in sql_logs)

    pg_store = SessionStore(backend=pg_backend)
    assert pg_store.backend_name == "postgres"
    pg_store.record_turn("pg-s1", "核查肾透析高频收费", "已汇总 12 笔", user_id="u-pg-1")
    assert any("%s" in q for q in sql_logs)

    fetched = pg_store.get_session("pg-s1", user_id="u-pg-1")
    assert fetched is not None and fetched["user_id"] == "u-pg-1"
    assert pg_store.get_session("pg-s1", user_id="u-pg-2") is None

    # Legacy JSON backfill works seamlessly on PostgreSQL backend via store abstraction
    history_mgr = HistoryManager(storage_dir=str(tmp_path / "pg_history"))
    history_mgr.save_turn("pg-legacy-1", "排查 ICU 耗材重复计费", "已完成")
    bf = backfill_legacy_history(pg_store, history_mgr, user_id="u-pg-1")
    assert bf["imported"] == 1
    assert any("ON CONFLICT (session_id) DO NOTHING" in q for q in sql_logs)

    listed = pg_store.list_sessions(user_id="u-pg-1")
    assert listed["total"] == 2

    # Factory: selects postgres when healthy, fails over to sqlite when unreachable
    with patch("app.core.memory.session_backends.PostgresSessionBackend", return_value=pg_backend):
        chosen = create_session_backend("postgres", db_path=str(tmp_path / "unused.db"))
        assert chosen.backend_name == "postgres"

    monkeypatch.setenv("SESSION_STORE_BACKEND", "postgres")
    with patch("app.core.memory.session_backends.PostgresSessionBackend", side_effect=RuntimeError("conn refused")):
        fallback_store = create_session_store(db_path=str(tmp_path / "fallback.db"))
        assert isinstance(fallback_store._backend, SQLiteSessionBackend)
        assert fallback_store.backend_name == "sqlite"
