"""
tests/unit/memory/test_session_test_isolation_and_cleanup.py
============================================================
验证：
1. 测试会话自动打标 is_test=True，list_sessions 默认隐藏，include_test=True 时可见
2. 旧库迁移自动将历史测试 session_id 回填为 is_test=1
3. 按时间（today/yesterday/last_7_days/last_30_days/older）与按内容聚合及批量清理（含置顶保护与 dry_run）
4. REST API (/agent/sessions, /agent/sessions/clusters, /agent/sessions/cleanup)
"""

from __future__ import annotations

import sqlite3
from datetime import datetime, timedelta, timezone
from unittest.mock import patch

import pytest
from fastapi import FastAPI
from starlette.testclient import TestClient

from app.api.envelope import register_api_exception_handlers
from app.api.routes import sessions as sessions_route
from app.core.memory.history import HistoryManager
from app.core.memory.session_cleanup import cluster_sessions, select_cleanup_targets
from app.core.memory.session_store import SessionStore


def _make_store(tmp_path):
    store = SessionStore(db_path=str(tmp_path / "sessions.db"))
    history = HistoryManager(storage_dir=str(tmp_path / "hist"))
    return store, history


def test_test_session_hidden_by_default_and_visible_when_enabled(tmp_path, monkeypatch):
    store, _ = _make_store(tmp_path)
    monkeypatch.delenv("PYTEST_CURRENT_TEST", raising=False)

    store.record_turn("user-real-1", "排查骨科耗材重复收费", "已核查", is_test=False)
    store.record_turn("test_sse_sess_1_True", "排查大额异常", "已核查")
    store.record_turn("custom-eval-run", "排查异常", "已核查", is_test=True)

    default_res = store.list_sessions()
    assert [s["session_id"] for s in default_res["items"]] == ["user-real-1"]
    assert default_res["total"] == 1

    with_test = store.list_sessions(include_test=True)
    ids = {s["session_id"] for s in with_test["items"]}
    assert ids == {"user-real-1", "test_sse_sess_1_True", "custom-eval-run"}
    by_id = {s["session_id"]: s for s in with_test["items"]}
    assert by_id["user-real-1"]["is_test"] is False
    assert by_id["test_sse_sess_1_True"]["is_test"] is True
    assert by_id["custom-eval-run"]["is_test"] is True


def test_legacy_sqlite_migration_marks_existing_test_rows(tmp_path):
    db_file = tmp_path / "legacy.db"
    with sqlite3.connect(str(db_file)) as conn:
        conn.execute(
            """
            CREATE TABLE chat_sessions (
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
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            )
            """
        )
        conn.execute(
            "INSERT INTO chat_sessions VALUES "
            "('sess-role-admin', 'default', 'default', 'audit', '新对话', 'fallback', '排查异常', 18, 0, 0, '2026-12-05T14:59:51Z', '2026-12-05T14:59:51Z'),"
            "('S-real-999', 'default', 'default', 'audit', '真实审计', 'fallback', '真实提问', 2, 0, 0, '2026-12-06T10:00:00Z', '2026-12-06T10:00:00Z')"
        )
        conn.commit()

    store = SessionStore(db_path=str(db_file))
    visible = store.list_sessions()
    assert [s["session_id"] for s in visible["items"]] == ["S-real-999"]
    all_rows = store.list_sessions(include_test=True)
    assert len(all_rows["items"]) == 2


def test_cluster_sessions_by_time_and_content():
    now = datetime(2026, 12, 6, 12, 0, tzinfo=timezone.utc)
    sessions = [
        {"session_id": "s1", "title": "排查大额异常", "updated_at": now.isoformat(), "pinned": True, "message_count": 4},
        {"session_id": "s2", "title": "排查大额异常", "updated_at": (now - timedelta(days=1)).isoformat(), "pinned": False, "message_count": 2},
        {"session_id": "s3", "title": "排查分解住院", "updated_at": (now - timedelta(days=40)).isoformat(), "pinned": False, "message_count": 6},
    ]

    time_clusters = cluster_sessions(sessions, by="time", now=now)
    assert [c["cluster_key"] for c in time_clusters] == ["today", "yesterday", "older"]

    content_clusters = cluster_sessions(sessions, by="content", now=now)
    assert content_clusters[0]["label"] == "排查大额异常"
    assert content_clusters[0]["count"] == 2
    assert content_clusters[0]["pinned_count"] == 1

    targets, skipped = select_cleanup_targets(sessions, mode="content", cluster_key=content_clusters[0]["cluster_key"])
    assert [t["session_id"] for t in targets] == ["s2"]
    assert skipped == 1


@pytest.mark.asyncio
async def test_cleanup_api_and_clusters_endpoints(tmp_path, monkeypatch):
    monkeypatch.delenv("PYTEST_CURRENT_TEST", raising=False)
    store, history = _make_store(tmp_path)

    store.record_turn("S-real-1", "排查分解住院", "回复1", is_test=False)
    store.record_turn("S-real-2", "排查分解住院", "回复2", is_test=False)
    store.record_turn("S-real-pin", "排查分解住院", "回复3", is_test=False)
    store.update_session("S-real-pin", pinned=True)
    store.record_turn("test_noise_1", "排查大额异常", "测试回复", is_test=True)

    app = FastAPI()
    register_api_exception_handlers(app)
    app.include_router(sessions_route.router)
    # POST /agent/sessions/cleanup 受 require_human_confirm 保护；此处验证清理业务契约，放行该依赖
    cleanup_route = next(r for r in sessions_route.router.routes if r.path.endswith("/cleanup"))

    async def _allow_human_confirm():
        return None

    app.dependency_overrides[cleanup_route.dependencies[0].dependency] = _allow_human_confirm
    client = TestClient(app)

    with (
        patch.object(sessions_route, "session_store", store),
        patch.object(sessions_route, "history_manager", history),
    ):
        # 默认不显示测试对话
        r_default = client.get("/agent/sessions").json()["data"]
        assert r_default["total"] == 3
        assert all(not item["is_test"] for item in r_default["items"])

        # 设置显示测试对话后可见
        r_all = client.get("/agent/sessions?include_test=true").json()["data"]
        assert r_all["total"] == 4

        # 内容聚类
        clusters = client.get("/agent/sessions/clusters?by=content").json()["data"]["clusters"]
        assert len(clusters) == 1
        assert clusters[0]["count"] == 3
        assert clusters[0]["pinned_count"] == 1

        # 清理测试对话（dry_run 先预览，再执行）
        dry = client.post("/agent/sessions/cleanup", json={"mode": "test", "dry_run": True}).json()["data"]
        assert dry["matched_count"] == 1
        assert dry["deleted_count"] == 0

        cleaned_test = client.post("/agent/sessions/cleanup", json={"mode": "test"}).json()["data"]
        assert cleaned_test["deleted_count"] == 1
        assert client.get("/agent/sessions?include_test=true").json()["data"]["total"] == 3

        # 按内容聚类清理，置顶会话受保护
        cleaned_content = client.post(
            "/agent/sessions/cleanup",
            json={"mode": "content", "cluster_key": clusters[0]["cluster_key"], "exclude_pinned": True},
        ).json()["data"]
        assert cleaned_content["deleted_count"] == 2
        assert cleaned_content["skipped_pinned"] == 1
        remaining = client.get("/agent/sessions").json()["data"]["items"]
        assert [r["session_id"] for r in remaining] == ["S-real-pin"]
