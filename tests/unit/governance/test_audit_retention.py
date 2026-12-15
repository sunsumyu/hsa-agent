"""Unit tests for anchor-preserving AuditRetentionJob (TDD)."""

from __future__ import annotations

import json
import sqlite3
import time
from pathlib import Path

from app.core.governance.audit_trail import (
    AuditRetentionJob,
    AuditTrail,
    RetentionResult,
)


def test_retention_archives_expired_entries_and_preserves_chain(tmp_path: Path) -> None:
    db_path = tmp_path / "audit.db"
    archive_dir = tmp_path / "archives"
    now = 1_800_000_000.0
    trail = AuditTrail(db_path=db_path)
    try:
        for i in range(3):
            trail.record(
                event_type="sql_exec",
                session_id="sess-old",
                principal_id="auditor-1",
                role="senior",
                action=f"old-action-{i + 1}",
                outcome="ok",
                input_summary=f"old-entry-{i + 1}",
                ts=now - (200 - i) * 86400,
            )
        for i in range(2):
            trail.record(
                event_type="human_gate",
                session_id="sess-new",
                principal_id="auditor-2",
                role="admin",
                action=f"new-action-{i + 1}",
                outcome="approved",
                input_summary=f"new-entry-{i + 1}",
                ts=now - (10 - i) * 86400,
            )
        trail.flush()

        # Capture the 3rd entry hash before archival
        old_entries = trail.query_session("sess-old", limit=10)
        assert [e.seq for e in old_entries] == [1, 2, 3]
        last_archived_hash = old_entries[-1].entry_hash

        result = AuditRetentionJob.run(
            trail,
            retention_days=180,
            archive_dir=archive_dir,
            now_ts=now,
        )
        assert isinstance(result, RetentionResult)
        assert result.archived_count == 3
        assert result.deleted_count == 3
        assert result.new_anchor_seq == 3
        assert result.new_anchor_hash == last_archived_hash
        assert result.archive_path is not None

        archive_file = Path(result.archive_path)
        assert archive_file.exists()
        assert archive_file.parent == archive_dir
        assert archive_file.suffix == ".jsonl"

        lines = [
            json.loads(line)
            for line in archive_file.read_text(encoding="utf-8").splitlines()
            if line.strip()
        ]
        assert len(lines) == 4  # 3 archived entries + 1 trailing anchor summary
        assert [row["seq"] for row in lines[:3]] == [1, 2, 3]
        summary = lines[3]
        assert summary["_type"] == "anchor_summary"
        assert summary["archived_count"] == 3
        assert summary["first_seq"] == 1
        assert summary["last_seq"] == 3
        assert summary["anchor_seq"] == 3
        assert summary["anchor_hash"] == last_archived_hash

        with sqlite3.connect(db_path) as conn:
            remaining_seqs = [
                r[0]
                for r in conn.execute("SELECT seq FROM audit_entries ORDER BY seq ASC").fetchall()
            ]
            meta = dict(conn.execute("SELECT key, value FROM audit_meta").fetchall())

        assert remaining_seqs == [4, 5]
        assert meta["anchor_seq"] == "3"
        assert meta["anchor_hash"] == last_archived_hash

        verification = trail.verify_chain()
        assert verification.valid is True
        assert verification.checked_count == 2
        assert verification.anchor_seq == 3
        assert verification.anchor_hash == last_archived_hash
        assert verification.head_seq == 5

        # Tampering the first remaining row must still be detected at exact seq=4
        with sqlite3.connect(db_path) as conn:
            conn.execute("UPDATE audit_entries SET outcome = 'tampered' WHERE seq = 4")
            conn.commit()

        tampered_check = trail.verify_chain()
        assert tampered_check.valid is False
        assert tampered_check.broken_at_seq == 4
    finally:
        trail.close()


def test_retention_noop_when_no_entries_expired(tmp_path: Path) -> None:
    db_path = tmp_path / "audit.db"
    archive_dir = tmp_path / "archives"
    now = 1_800_000_000.0
    trail = AuditTrail(db_path=db_path)
    try:
        for i in range(2):
            trail.record(
                event_type="tool_call",
                session_id="sess-recent",
                action=f"recent-{i + 1}",
                outcome="ok",
                ts=now - (5 - i) * 86400,
            )
        trail.flush()

        result = AuditRetentionJob.run(
            trail,
            retention_days=180,
            archive_dir=archive_dir,
            now_ts=now,
        )
        assert result.archived_count == 0
        assert result.deleted_count == 0
        assert result.archive_path is None
        assert result.new_anchor_seq == 0
        assert result.new_anchor_hash == "GENESIS"
        assert not list(archive_dir.glob("*.jsonl")) if archive_dir.exists() else True

        verification = trail.verify_chain()
        assert verification.valid is True
        assert verification.checked_count == 2
    finally:
        trail.close()


def test_retention_all_entries_expired_leaves_valid_chain_for_new_writes(tmp_path: Path) -> None:
    db_path = tmp_path / "audit.db"
    archive_dir = tmp_path / "archives"
    now = 1_800_000_000.0
    trail = AuditTrail(db_path=db_path)
    try:
        for i in range(2):
            trail.record(
                event_type="api_write",
                session_id="sess-all-old",
                action=f"old-{i + 1}",
                outcome="ok",
                ts=now - (220 - i) * 86400,
            )
        trail.flush()

        result = AuditRetentionJob.run(
            trail,
            retention_days=180,
            archive_dir=archive_dir,
            now_ts=now,
        )
        assert result.archived_count == 2
        assert result.deleted_count == 2
        assert result.new_anchor_seq == 2

        empty_check = trail.verify_chain()
        assert empty_check.valid is True
        assert empty_check.checked_count == 0
        assert empty_check.anchor_seq == 2
        assert empty_check.anchor_hash == result.new_anchor_hash

        # Subsequent writes continue chaining from the updated Genesis Anchor
        trail.record(
            event_type="api_write",
            session_id="sess-after",
            action="after-retention",
            outcome="ok",
            ts=now,
        )
        trail.flush()

        after_entries = trail.query_session("sess-after", limit=10)
        assert len(after_entries) == 1
        assert after_entries[0].seq == 3
        assert after_entries[0].prev_hash == result.new_anchor_hash

        after_check = trail.verify_chain()
        assert after_check.valid is True
        assert after_check.checked_count == 1
        assert after_check.head_seq == 3
    finally:
        trail.close()
