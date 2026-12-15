"""Unit tests for two-step human confirmation on high-risk HTTP API routes."""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.api.egress.contracts import Audience
from app.api.routes import memory as memory_route
from app.api.routes import prompts as prompts_route
from app.api.routes import sessions as sessions_route
from app.core.context.context import principal_context
from app.core.governance.principal import Principal


@pytest.fixture
def admin_principal():
    token = principal_context.set(Principal("u_admin", "admin", "t1", Audience.ADMIN, "jwt"))
    try:
        yield
    finally:
        principal_context.reset(token)


def _make_client() -> TestClient:
    app = FastAPI()
    app.include_router(prompts_route.router)
    app.include_router(memory_route.router)
    app.include_router(sessions_route.router)
    return TestClient(app)


def test_prompts_rollback_requires_human_confirm(monkeypatch, admin_principal):
    rollback_mock = MagicMock(return_value=None)
    monkeypatch.setattr(prompts_route.prompt_version_manager, "rollback_prompt_version", rollback_mock)
    client = _make_client()
    payload = {"prompt_id": "test_prompt", "target_version": "1.0"}

    # Step 1: without X-Confirm-Token -> 202, underlying manager not called
    resp_202 = client.post("/api/prompts/rollback", json=payload)
    assert resp_202.status_code == 202
    detail = resp_202.json()["detail"]
    assert detail["requires_confirmation"] is True
    assert detail["action_id"] == "prompt_rollback"
    confirm_token = detail["confirm_token"]
    assert confirm_token
    rollback_mock.assert_not_called()

    # Step 2: modified body -> 409, still not called
    resp_409 = client.post(
        "/api/prompts/rollback",
        json={"prompt_id": "test_prompt", "target_version": "2.0"},
        headers={"X-Confirm-Token": confirm_token},
    )
    assert resp_409.status_code == 409
    rollback_mock.assert_not_called()

    # Step 3: identical body with token -> 200 and executes
    resp_200 = client.post(
        "/api/prompts/rollback",
        json=payload,
        headers={"X-Confirm-Token": confirm_token},
    )
    assert resp_200.status_code == 200
    rollback_mock.assert_called_once_with(prompt_id="test_prompt", target_version="1.0")


def test_memory_forget_requires_human_confirm(monkeypatch, admin_principal):
    from app.core.memory import manager as memory_manager

    forget_mock = AsyncMock(return_value={"deleted": 2})
    monkeypatch.setattr(memory_manager.memory_hub, "forget_memories", forget_mock)
    client = _make_client()

    # Step 1: without X-Confirm-Token -> 202, underlying hub not called
    resp_202 = client.post("/api/memory/forget?strategy=combined&threshold=0.2&max_age_days=30")
    assert resp_202.status_code == 202
    detail = resp_202.json()["detail"]
    assert detail["requires_confirmation"] is True
    assert detail["action_id"] == "memory_forget"
    confirm_token = detail["confirm_token"]
    assert confirm_token
    forget_mock.assert_not_called()

    # Step 2: modified query -> 409, still not called
    resp_409 = client.post(
        "/api/memory/forget?strategy=time_based&threshold=0.2&max_age_days=30",
        headers={"X-Confirm-Token": confirm_token},
    )
    assert resp_409.status_code == 409
    forget_mock.assert_not_called()

    # Step 3: identical query with token -> 200 and executes
    resp_200 = client.post(
        "/api/memory/forget?strategy=combined&threshold=0.2&max_age_days=30",
        headers={"X-Confirm-Token": confirm_token},
    )
    assert resp_200.status_code == 200
    forget_mock.assert_awaited_once_with(strategy="combined", threshold=0.2, max_age_days=30)


def test_sessions_cleanup_requires_human_confirm(monkeypatch, admin_principal):
    cleanup_mock = AsyncMock(return_value={"deleted_count": 3})
    monkeypatch.setattr(sessions_route.session_store, "cleanup_sessions", cleanup_mock)
    client = _make_client()
    payload = {"mode": "test", "dry_run": False}

    # Step 1: without X-Confirm-Token -> 202, underlying store not called
    resp_202 = client.post("/agent/sessions/cleanup", json=payload)
    assert resp_202.status_code == 202
    detail = resp_202.json()["detail"]
    assert detail["requires_confirmation"] is True
    assert detail["action_id"] == "session_cleanup_or_delete"
    confirm_token = detail["confirm_token"]
    assert confirm_token
    cleanup_mock.assert_not_called()

    # Step 2: modified body -> 409, still not called
    resp_409 = client.post(
        "/agent/sessions/cleanup",
        json={"mode": "test", "dry_run": True},
        headers={"X-Confirm-Token": confirm_token},
    )
    assert resp_409.status_code == 409
    cleanup_mock.assert_not_called()

    # Step 3: identical body with token -> 200 and executes
    resp_200 = client.post(
        "/agent/sessions/cleanup",
        json=payload,
        headers={"X-Confirm-Token": confirm_token},
    )
    assert resp_200.status_code == 200
    cleanup_mock.assert_awaited_once()


def test_session_delete_requires_human_confirm(monkeypatch, admin_principal):
    delete_mock = AsyncMock(return_value=True)
    monkeypatch.setattr(sessions_route.session_store, "delete_session_cascade", delete_mock)
    client = _make_client()

    # Step 1: without X-Confirm-Token -> 202, underlying store not called
    resp_202 = client.delete("/agent/sessions/sess-123")
    assert resp_202.status_code == 202
    detail = resp_202.json()["detail"]
    assert detail["requires_confirmation"] is True
    assert detail["action_id"] == "session_cleanup_or_delete"
    confirm_token = detail["confirm_token"]
    assert confirm_token
    delete_mock.assert_not_called()

    # Step 2: modified path/query -> 409, still not called
    resp_409 = client.delete(
        "/agent/sessions/sess-999",
        headers={"X-Confirm-Token": confirm_token},
    )
    assert resp_409.status_code == 409
    delete_mock.assert_not_called()

    # Step 3: identical request with token -> 200 and executes
    resp_200 = client.delete(
        "/agent/sessions/sess-123",
        headers={"X-Confirm-Token": confirm_token},
    )
    assert resp_200.status_code == 200
    delete_mock.assert_awaited_once()
