"""Unit tests for unified SHA-256 hash-chained AuditTrail (TDD)."""

from __future__ import annotations

import json
import sqlite3
import threading
import time
from pathlib import Path

import pytest

from app.core.governance.audit_trail import (
    AuditEntry,
    AuditTrail,
    ChainVerificationResult,
    get_audit_trail,
)


def test_pii_sanitization_and_summary_truncation(tmp_path: Path) -> None:
    db_path = tmp_path / "audit.db"
    trail = AuditTrail(db_path=db_path, summary_max_chars=40)
    try:
        trail.record(
            event_type="tool_call",
            session_id="sess-pii",
            principal_id="user-1",
            role="senior",
            action="execute_audit_sql",
            outcome="ok",
            input_summary="身份证 110101199001011234 手机 13812345678 查询超长文本需要被截断",
            params_sanitized={
                "api_key": "sk-super-secret-12345",
                "access_token": "tok-abcdef",
                "phone": "13987654321",
                "id_card": "31010119851212001X",
                "token_count": 120,
            },
            result_pointer={"run_id": "run-1", "checkpoint_id": "cp-1", "sql_hash": "abc123"},
        )
        trail.flush()

        entries = trail.query_session("sess-pii", limit=10)
        assert len(entries) == 1
        entry = entries[0]
        assert isinstance(entry, AuditEntry)
        assert len(entry.input_summary) <= 40
        assert "110101199001011234" not in entry.input_summary
        assert "13812345678" not in entry.input_summary
        assert entry.params_sanitized["api_key"] == "[REDACTED]"
        assert entry.params_sanitized["access_token"] == "[REDACTED]"
        assert entry.params_sanitized["phone"] == "139****4321"
        assert entry.params_sanitized["id_card"] == "310101**********001X"
        assert entry.params_sanitized["token_count"] == 120
    finally:
        trail.close()


def test_record_flush_query_session_and_verify_chain(tmp_path: Path) -> None:
    db_path = tmp_path / "audit.db"
    trail = AuditTrail(db_path=db_path)
    try:
        # Verify audit_meta genesis anchor initialization
        with sqlite3.connect(db_path) as conn:
            meta = dict(conn.execute("SELECT key, value FROM audit_meta").fetchall())
        assert meta["anchor_seq"] == "0"
        assert meta["anchor_hash"] == "GENESIS"

        trail.record(
            event_type="sql_exec",
            session_id="sess-1",
            principal_id="auditor-a",
            role="senior",
            tenant_id="tenant-hz",
            action="execute_audit_sql",
            outcome="ok",
            input_summary="SELECT count(*) FROM claims",
            result_pointer={"run_id": "r1", "checkpoint_id": "c1", "sql_hash": "sha256:111"},
        )
        trail.record(
            event_type="human_gate",
            session_id="sess-1",
            principal_id="auditor-a",
            role="senior",
            tenant_id="tenant-hz",
            action="hsa_high_risk_audit",
            outcome="approved",
            input_summary="Approved high-risk audit",
            result_pointer={"run_id": "r1", "checkpoint_id": "c2", "sql_hash": "sha256:222"},
        )
        trail.record(
            event_type="auth_deny",
            session_id="sess-2",
            principal_id="anonymous",
            role="junior",
            action="GET /api/audit/replay",
            outcome="denied",
            input_summary="Missing admin token",
        )
        trail.flush()

        sess1 = trail.query_session("sess-1", limit=10)
        assert [e.seq for e in sess1] == [1, 2]
        assert sess1[0].prev_hash == "GENESIS"
        assert sess1[1].prev_hash == sess1[0].entry_hash
        assert sess1[0].result_pointer == {
            "run_id": "r1",
            "checkpoint_id": "c1",
            "sql_hash": "sha256:111",
        }
        assert sess1[1].result_pointer["checkpoint_id"] == "c2"

        limited = trail.query_session("sess-1", limit=1)
        assert len(limited) == 1
        assert limited[0].seq == 1

        verification = trail.verify_chain()
        assert isinstance(verification, ChainVerificationResult)
        assert verification.valid is True
        assert verification.checked_count == 3
        assert verification.broken_at_seq is None
        assert verification.head_seq == 3
    finally:
        trail.close()


@pytest.mark.parametrize(
    "sql_update",
    [
        "UPDATE audit_entries SET outcome = 'ok' WHERE seq = 2",
        "UPDATE audit_entries SET input_summary = 'tampered' WHERE seq = 2",
        "UPDATE audit_entries SET params_sanitized = '{\"x\":1}' WHERE seq = 2",
        "UPDATE audit_entries SET result_pointer = '{\"run_id\":\"fake\"}' WHERE seq = 2",
        "UPDATE audit_entries SET prev_hash = 'deadbeef' WHERE seq = 2",
    ],
)
def test_tampering_any_field_detected_at_exact_seq(tmp_path: Path, sql_update: str) -> None:
    db_path = tmp_path / "audit.db"
    trail = AuditTrail(db_path=db_path)
    try:
        for i in range(3):
            trail.record(
                event_type="api_write",
                session_id="sess-tamper",
                principal_id="admin-1",
                role="admin",
                action=f"action-{i + 1}",
                outcome="denied" if i == 1 else "ok",
                input_summary=f"entry-{i + 1}",
                params_sanitized={"step": i + 1},
                result_pointer={"run_id": f"r-{i + 1}"},
            )
        trail.flush()
        assert trail.verify_chain().valid is True

        with sqlite3.connect(db_path) as conn:
            conn.execute(sql_update)
            conn.commit()

        result = trail.verify_chain()
        assert result.valid is False
        assert result.broken_at_seq == 2
    finally:
        trail.close()


def test_high_risk_event_falls_back_to_sync_write_when_queue_full(tmp_path: Path) -> None:
    db_path = tmp_path / "audit.db"
    trail = AuditTrail(db_path=db_path, max_queue_size=1)
    try:
        # Block the writer thread by holding _write_lock while filling the 1-slot queue
        with trail._write_lock:
            # First item enters queue (or is picked up by writer which then blocks on _write_lock)
            trail.record(
                event_type="tool_call",
                session_id="sess-q",
                action="filler-1",
                outcome="ok",
            )
            # Ensure queue is full
            trail.record(
                event_type="tool_call",
                session_id="sess-q",
                action="filler-2",
                outcome="ok",
            )

        # Now writer is free, but let's test explicit queue.Full path via monkeypatch
        def _raise_full(*args, **kwargs):
            import queue
            raise queue.Full

        orig_put = trail._queue.put_nowait
        trail._queue.put_nowait = _raise_full  # type: ignore[method-assign]
        try:
            trail.record(
                event_type="auth_deny",
                session_id="sess-q",
                action="POST /api/prompts/rollback",
                outcome="denied",
            )
            trail.record(
                event_type="human_gate",
                session_id="sess-q",
                action="prompt_rollback",
                outcome="rejected",
            )
            trail.record(
                event_type="api_write",
                session_id="sess-q",
                action="POST /api/memory/forget",
                outcome="ok",
            )
        finally:
            trail._queue.put_nowait = orig_put  # type: ignore[method-assign]

        trail.flush()
        entries = trail.query_session("sess-q", limit=20)
        actions = [e.action for e in entries]
        assert "POST /api/prompts/rollback" in actions
        assert "prompt_rollback" in actions
        assert "POST /api/memory/forget" in actions
        assert trail.verify_chain().valid is True
    finally:
        trail.close()


def test_get_audit_trail_singleton() -> None:
    t1 = get_audit_trail()
    t2 = get_audit_trail()
    assert t1 is t2


def test_cross_instance_seq_collision_recovers_and_preserves_chain(tmp_path: Path) -> None:
    db_path = tmp_path / "audit_collision.db"
    t1 = AuditTrail(db_path=db_path)
    t2 = AuditTrail(db_path=db_path)
    try:
        t1.record(event_type="sql_exec", session_id="s-col", action="t1-first", outcome="ok")
        t1.flush()

        # t2 still has stale _last_seq == 0; recording should hit IntegrityError,
        # refresh chain head from SQLite, and append at seq=2 cleanly.
        t2.record(event_type="sql_exec", session_id="s-col", action="t2-second", outcome="ok")
        t2.flush()

        entries = t2.query_session("s-col", limit=10)
        assert [e.action for e in entries] == ["t1-first", "t2-second"]
        assert [e.seq for e in entries] == [1, 2]
        assert t2.verify_chain().valid is True
    finally:
        t1.close()
        t2.close()
