"""Anchor-preserving JSONL archival and retention job for AuditTrail."""

from __future__ import annotations

import json
import time
from pathlib import Path
from typing import TYPE_CHECKING, List, Optional, Union

from pydantic import BaseModel

from app.core.governance.policy_engine import get_governance_policy

if TYPE_CHECKING:
    from app.core.governance.audit_trail import AuditEntry, AuditTrail

_DEFAULT_ARCHIVE_DIR = Path("data/history/audit_archives")
_DEFAULT_RETENTION_DAYS = 180


class RetentionResult(BaseModel):
    """Result of an anchor-preserving audit archival/retention run."""

    archived_count: int = 0
    deleted_count: int = 0
    archive_path: Optional[str] = None
    new_anchor_seq: int = 0
    new_anchor_hash: str = "GENESIS"


def _resolve_retention_days() -> int:
    """Read audit retention_days from governance policy."""
    try:
        return max(0, int(get_governance_policy().audit.retention_days))
    except Exception:
        return _DEFAULT_RETENTION_DAYS


def _write_archive_jsonl(
    archive_dir: Union[str, Path],
    expired_entries: List[AuditEntry],
    *,
    prev_anchor_seq: int,
    prev_anchor_hash: str,
    new_anchor_seq: int,
    new_anchor_hash: str,
    cutoff_ts: float,
    current_ts: float,
) -> Path:
    """Write expired audit entries and anchor summary to a JSONL archive file."""
    archive_dir_path = Path(archive_dir)
    archive_dir_path.mkdir(parents=True, exist_ok=True)
    archive_file = (
        archive_dir_path
        / f"audit_archive_{expired_entries[0].seq}_{new_anchor_seq}_{int(current_ts)}.jsonl"
    )
    summary = {
        "_type": "anchor_summary",
        "archived_count": len(expired_entries),
        "first_seq": expired_entries[0].seq,
        "last_seq": new_anchor_seq,
        "prev_anchor_seq": prev_anchor_seq,
        "prev_anchor_hash": prev_anchor_hash,
        "anchor_seq": new_anchor_seq,
        "anchor_hash": new_anchor_hash,
        "cutoff_ts": cutoff_ts,
        "archived_at": current_ts,
    }
    with archive_file.open("w", encoding="utf-8") as fh:
        for entry in expired_entries:
            fh.write(json.dumps(entry.model_dump(), sort_keys=True, ensure_ascii=False))
            fh.write("\n")
        fh.write(json.dumps(summary, sort_keys=True, ensure_ascii=False))
        fh.write("\n")
        fh.flush()
    return archive_file


class AuditRetentionJob:
    """Archive expired audit entries to JSONL and advance the Genesis Anchor."""

    @classmethod
    def run(
        cls,
        trail: AuditTrail,
        *,
        retention_days: Optional[int] = None,
        archive_dir: Union[str, Path] = _DEFAULT_ARCHIVE_DIR,
        now_ts: Optional[float] = None,
    ) -> RetentionResult:
        """Archive contiguous expired rows, advance audit_meta anchor, and delete archived rows."""
        days = _resolve_retention_days() if retention_days is None else max(0, int(retention_days))
        current_ts = float(now_ts if now_ts is not None else time.time())
        cutoff_ts = current_ts - days * 86400.0

        trail.flush()

        with trail._write_lock:
            meta = dict(trail._conn.execute("SELECT key, value FROM audit_meta").fetchall())
            anchor_seq = int(meta.get("anchor_seq", "0"))
            anchor_hash = str(meta.get("anchor_hash", "GENESIS"))

            rows = trail._conn.execute(
                "SELECT seq, ts, event_type, session_id, principal_id, role, tenant_id, "
                "action, outcome, input_summary, params_sanitized, result_pointer, "
                "prev_hash, entry_hash FROM audit_entries ORDER BY seq ASC"
            ).fetchall()

            expired_entries: List[AuditEntry] = []
            for row in rows:
                if float(row[1]) < cutoff_ts:
                    expired_entries.append(trail._row_to_entry(row))
                else:
                    # Stop at the first non-expired row so the remaining chain stays contiguous
                    break

            if not expired_entries:
                return RetentionResult(
                    archived_count=0,
                    deleted_count=0,
                    archive_path=None,
                    new_anchor_seq=anchor_seq,
                    new_anchor_hash=anchor_hash,
                )

            last_entry = expired_entries[-1]
            new_anchor_seq = last_entry.seq
            new_anchor_hash = last_entry.entry_hash

            archive_file = _write_archive_jsonl(
                archive_dir,
                expired_entries,
                prev_anchor_seq=anchor_seq,
                prev_anchor_hash=anchor_hash,
                new_anchor_seq=new_anchor_seq,
                new_anchor_hash=new_anchor_hash,
                cutoff_ts=cutoff_ts,
                current_ts=current_ts,
            )

            trail._conn.execute(
                "INSERT OR REPLACE INTO audit_meta (key, value) VALUES ('anchor_seq', ?)",
                (str(new_anchor_seq),),
            )
            trail._conn.execute(
                "INSERT OR REPLACE INTO audit_meta (key, value) VALUES ('anchor_hash', ?)",
                (new_anchor_hash,),
            )
            trail._conn.execute(
                "DELETE FROM audit_entries WHERE seq <= ?",
                (new_anchor_seq,),
            )
            trail._conn.commit()

        return RetentionResult(
            archived_count=len(expired_entries),
            deleted_count=len(expired_entries),
            archive_path=str(archive_file),
            new_anchor_seq=new_anchor_seq,
            new_anchor_hash=new_anchor_hash,
        )
