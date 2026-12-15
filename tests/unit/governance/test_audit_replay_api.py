"""Unit tests for governance audit hooks and admin-only replay/verify endpoints."""

from __future__ import annotations

from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.api.egress.contracts import Audience
from app.api.egress.route_guard import register_plane_guard
from app.api.routes.governance import router as governance_router
from app.core.context.context import principal_context
from app.core.governance import audit_trail as audit_trail_mod
from app.core.governance.audit_trail import AuditTrail
from app.core.governance.human_gate import HumanGate
from app.core.governance.principal import Principal
from app.core.permission_manager import PermissionDeniedError, PermissionManager
from domains.hsa.skills.sql.sql_security_gateway import HSASQLSecurityGateway


@pytest.fixture
def isolated_audit_trail(tmp_path: Path, monkeypatch):
    """Provide an isolated AuditTrail singleton backed by tmp_path."""
    trail = AuditTrail(db_path=tmp_path / "audit_replay_test.db", enabled=True)
    monkeypatch.setattr(audit_trail_mod, "_AUDIT_TRAIL_INSTANCE", trail)
    try:
        yield trail
    finally:
        trail.close()
        monkeypatch.setattr(audit_trail_mod, "_AUDIT_TRAIL_INSTANCE", None)


def _make_admin_client(monkeypatch) -> TestClient:
    monkeypatch.setenv("ARGUS_ADMIN_TOKEN", "test-admin-secret")
    monkeypatch.delenv("ARGUS_JWT_SECRET", raising=False)
    app = FastAPI()
    register_plane_guard(app)
    app.include_router(governance_router)
    return TestClient(app)


def test_audit_replay_and_verify_require_admin(isolated_audit_trail, monkeypatch) -> None:
    client = _make_admin_client(monkeypatch)

    resp_replay = client.get("/api/audit/replay?session_id=sess-1")
    assert resp_replay.status_code == 403

    resp_verify = client.get("/api/audit/verify")
    assert resp_verify.status_code == 403


def test_audit_replay_flushes_and_returns_entries_with_result_pointer(
    isolated_audit_trail, monkeypatch
) -> None:
    client = _make_admin_client(monkeypatch)

    # Record without calling flush() manually; endpoint must flush before querying
    isolated_audit_trail.record(
        event_type="tool_call",
        session_id="sess-replay-1",
        principal_id="auditor-1",
        role="senior",
        action="execute_audit_sql",
        outcome="ok",
        input_summary="SELECT count(*) FROM claims",
        result_pointer={"run_id": "run-42", "sql_hash": "sha256:deadbeef"},
    )

    resp = client.get(
        "/api/audit/replay?session_id=sess-replay-1",
        headers={"X-Argus-Admin-Token": "test-admin-secret"},
    )
    assert resp.status_code == 200
    body = resp.json()
    assert body["ok"] is True
    assert body["session_id"] == "sess-replay-1"
    assert body["count"] == 1
    assert len(body["entries"]) == 1
    entry = body["entries"][0]
    assert entry["event_type"] == "tool_call"
    assert entry["result_pointer"]["run_id"] == "run-42"
    assert entry["result_pointer"]["sql_hash"] == "sha256:deadbeef"


def test_audit_verify_returns_valid_chain(isolated_audit_trail, monkeypatch) -> None:
    client = _make_admin_client(monkeypatch)

    isolated_audit_trail.record(
        event_type="api_write",
        session_id="sess-verify-1",
        principal_id="admin-1",
        role="admin",
        action="policy_reload",
        outcome="ok",
        result_pointer={"version": "1.0"},
    )

    resp = client.get(
        "/api/audit/verify",
        headers={"X-Argus-Admin-Token": "test-admin-secret"},
    )
    assert resp.status_code == 200
    body = resp.json()
    assert body["ok"] is True
    assert body["valid"] is True
    assert body["checked_count"] == 1


def test_auth_deny_recorded_on_403_and_401(isolated_audit_trail, monkeypatch) -> None:
    client = _make_admin_client(monkeypatch)
    resp_403 = client.get(
        "/api/audit/verify",
        headers={"X-Session-Id": "sess-auth-deny"},
    )
    assert resp_403.status_code == 403

    isolated_audit_trail.flush()
    entries = isolated_audit_trail.query_session("sess-auth-deny", limit=10)
    assert any(e.event_type == "auth_deny" and e.outcome == "denied_403" for e in entries)


def test_permission_deny_recorded_on_tool_and_scope_denial(isolated_audit_trail) -> None:
    pm = PermissionManager()
    principal = Principal("u_jr", "junior", "t1", Audience.END_USER, "jwt")
    tok = principal_context.set(principal)
    try:
        with pytest.raises(PermissionDeniedError):
            pm.assert_tool_allowed("execute_audit_sql", user_id="u_jr")
        assert pm.is_scope_allowed("clickhouse_readonly", mode="read") is False
    finally:
        principal_context.reset(tok)

    isolated_audit_trail.flush()
    with isolated_audit_trail._write_lock:
        rows = isolated_audit_trail._conn.execute(
            "SELECT event_type, action, outcome FROM audit_entries ORDER BY seq ASC"
        ).fetchall()
    assert ("permission_deny", "tool:execute_audit_sql", "denied") in rows
    assert ("permission_deny", "scope:clickhouse_readonly:read", "denied") in rows


def test_human_gate_events_recorded(isolated_audit_trail) -> None:
    gate = HumanGate()
    principal = Principal("u_admin", "admin", "t1", Audience.ADMIN, "jwt")

    rec = gate.token_store.issue(
        action_id="prompt_rollback",
        principal=principal,
        payload_hash="abc123",
        ttl_seconds=60,
    )
    gate.token_store.consume(
        rec.token_id,
        principal=principal,
        payload_hash="abc123",
        expected_action_id="prompt_rollback",
    )

    payload = gate.build_graph_payload("hsa_high_risk_audit", "high_risk", "review")
    decision = gate.evaluate_graph_resume(payload, "approve", principal=principal)
    assert decision.approved is True

    isolated_audit_trail.flush()
    with isolated_audit_trail._write_lock:
        rows = isolated_audit_trail._conn.execute(
            "SELECT event_type, action, outcome FROM audit_entries ORDER BY seq ASC"
        ).fetchall()
    assert ("human_gate", "prompt_rollback", "token_issued") in rows
    assert ("human_gate", "prompt_rollback", "token_consumed") in rows
    assert ("human_gate", "hsa_high_risk_audit", "approved") in rows


def test_sql_security_gateway_records_sql_exec_with_hash(isolated_audit_trail) -> None:
    gw = HSASQLSecurityGateway()
    expr = gw.parse_ast("SELECT count(*) FROM claims")
    assert expr is not None

    isolated_audit_trail.flush()
    with isolated_audit_trail._write_lock:
        rows = isolated_audit_trail._conn.execute(
            "SELECT event_type, action, outcome, result_pointer FROM audit_entries ORDER BY seq ASC"
        ).fetchall()
    assert len(rows) >= 1
    assert any(r[0] == "sql_exec" and r[1] == "parse_ast" and "sql_hash" in r[3] for r in rows)
