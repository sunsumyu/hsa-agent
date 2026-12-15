"""Unit tests for HumanGate core contract and ConfirmTokenStore."""

from __future__ import annotations

import time

import pytest
from fastapi import Depends, FastAPI
from fastapi.testclient import TestClient

from app.api.egress.contracts import Audience
from app.core.context.context import principal_context
from app.core.governance.human_gate import (
    ApprovalDecision,
    ApprovalPromptPayload,
    ConfirmTokenError,
    ConfirmTokenStore,
    HumanGate,
    require_human_confirm,
)
from app.core.governance.principal import Principal


def test_confirm_token_lifecycle_and_tamper_rejection():
    store = ConfirmTokenStore()
    p = Principal("u1", "admin", "t1", Audience.ADMIN, "jwt")
    rec = store.issue(action_id="prompt_rollback", principal=p, payload_hash="abc123", ttl_seconds=60)

    # Wrong payload_hash rejected
    with pytest.raises(ConfirmTokenError) as exc_info:
        store.consume(rec.token_id, principal=p, payload_hash="tampered")
    assert exc_info.value.status_code == 409

    # Wrong user rejected
    other = Principal("u2", "admin", "t1", Audience.ADMIN, "jwt")
    with pytest.raises(ConfirmTokenError) as exc_info2:
        store.consume(rec.token_id, principal=other, payload_hash="abc123")
    assert exc_info2.value.status_code == 403

    # Valid consume succeeds once, replay fails
    consumed = store.consume(rec.token_id, principal=p, payload_hash="abc123")
    assert consumed.action_id == "prompt_rollback"
    with pytest.raises(ConfirmTokenError) as exc_replay:
        store.consume(rec.token_id, principal=p, payload_hash="abc123")
    assert exc_replay.value.status_code == 409


def test_confirm_token_missing_and_expired():
    store = ConfirmTokenStore()
    p = Principal("u1", "admin", "t1", Audience.ADMIN, "jwt")

    with pytest.raises(ConfirmTokenError) as exc_missing:
        store.consume("nonexistent-token", principal=p, payload_hash="abc123")
    assert exc_missing.value.status_code == 409

    rec = store.issue(action_id="prompt_rollback", principal=p, payload_hash="abc123", ttl_seconds=-1)
    with pytest.raises(ConfirmTokenError) as exc_expired:
        store.consume(rec.token_id, principal=p, payload_hash="abc123")
    assert exc_expired.value.status_code == 409


def test_graph_resume_timeout_auto_rejects():
    gate = HumanGate()
    payload = ApprovalPromptPayload(
        action_id="hsa_high_risk_audit",
        risk_reason="high risk",
        summary="summary",
        min_role="senior",
        created_at=time.time() - 1000,
        expires_at=time.time() - 10,
    )
    decision = gate.evaluate_graph_resume(
        payload,
        resume_value="approve",
        principal=Principal("u1", "senior", "t1", Audience.END_USER, "jwt"),
    )
    assert isinstance(decision, ApprovalDecision)
    assert decision.approved is False
    assert decision.timed_out is True


def test_graph_resume_role_check_and_decision_parsing():
    gate = HumanGate()
    payload = gate.build_graph_payload(
        action_id="hsa_high_risk_audit",
        risk_reason="high risk",
        summary="summary",
    )
    assert payload.min_role == "senior"

    # Junior cannot approve senior-gated action
    junior = Principal("u_jr", "junior", "t1", Audience.END_USER, "jwt")
    jr_decision = gate.evaluate_graph_resume(payload, resume_value="approve", principal=junior)
    assert jr_decision.approved is False
    assert jr_decision.timed_out is False

    # Senior can approve
    senior = Principal("u_sr", "senior", "t1", Audience.END_USER, "jwt")
    sr_approve = gate.evaluate_graph_resume(payload, resume_value="approve", principal=senior)
    assert sr_approve.approved is True
    assert sr_approve.timed_out is False
    assert sr_approve.decided_by == "u_sr"

    # Admin can approve senior-gated action
    admin = Principal("u_ad", "admin", "t1", Audience.ADMIN, "jwt")
    ad_approve = gate.evaluate_graph_resume(
        payload,
        resume_value={"approved": True, "note": "verified"},
        principal=admin,
    )
    assert ad_approve.approved is True
    assert ad_approve.decision_note == "verified"

    # Reject & skip notes
    sr_reject = gate.evaluate_graph_resume(payload, resume_value="reject: unsafe", principal=senior)
    assert sr_reject.approved is False
    assert sr_reject.timed_out is False

    sr_skip = gate.evaluate_graph_resume(payload, resume_value="跳过", principal=senior)
    assert sr_skip.approved is False
    assert sr_skip.timed_out is False


def test_require_human_confirm_fastapi_dependency():
    app = FastAPI()

    @app.post("/api/prompts/rollback")
    async def rollback(payload: dict, _=Depends(require_human_confirm("prompt_rollback"))):
        return {"ok": True, "payload": payload}

    client = TestClient(app)

    # Insufficient role -> 403
    token = principal_context.set(Principal("u_sr", "senior", "t1", Audience.END_USER, "jwt"))
    try:
        resp_forbidden = client.post("/api/prompts/rollback", json={"version": 1})
        assert resp_forbidden.status_code == 403
    finally:
        principal_context.reset(token)

    # Admin without token -> 202 with confirm_token
    token = principal_context.set(Principal("u_ad", "admin", "t1", Audience.ADMIN, "jwt"))
    try:
        resp_202 = client.post("/api/prompts/rollback", json={"version": 1})
        assert resp_202.status_code == 202
        detail = resp_202.json()["detail"]
        assert detail["requires_confirmation"] is True
        assert detail["action_id"] == "prompt_rollback"
        confirm_token = detail["confirm_token"]

        # Tampered body -> 409
        resp_409 = client.post(
            "/api/prompts/rollback",
            json={"version": 2},
            headers={"X-Confirm-Token": confirm_token},
        )
        assert resp_409.status_code == 409

        # Matching body -> 200
        resp_200 = client.post(
            "/api/prompts/rollback",
            json={"version": 1},
            headers={"X-Confirm-Token": confirm_token},
        )
        assert resp_200.status_code == 200
        assert resp_200.json()["ok"] is True
    finally:
        principal_context.reset(token)
