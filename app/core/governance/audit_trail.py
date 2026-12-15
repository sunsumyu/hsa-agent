"""Unified SHA-256 hash-chained AuditTrail with async non-breaking writer."""

from __future__ import annotations

import hashlib
import json
import queue
import sqlite3
import threading
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple, Union

from loguru import logger
from pydantic import BaseModel, Field

from app.core.governance.policy_engine import get_governance_policy
from app.core.observability.governance import PIISanitizer

HIGH_RISK_EVENTS = frozenset({"auth_deny", "human_gate", "api_write"})
_DEFAULT_DB_PATH = Path("data/history/audit_trail.db")
_DEFAULT_ARCHIVE_DIR = Path("data/history/audit_archives")
_DEFAULT_SUMMARY_MAX_CHARS = 500
_DEFAULT_RETENTION_DAYS = 180


class AuditEntry(BaseModel):
    """Immutable-schema audit ledger record."""

    seq: int = 0
    ts: float = Field(default_factory=time.time)
    event_type: str
    session_id: Optional[str] = None
    principal_id: str = "anonymous"
    role: str = "junior"
    tenant_id: Optional[str] = None
    action: str = ""
    outcome: str = "ok"
    input_summary: str = ""
    params_sanitized: Dict[str, Any] = Field(default_factory=dict)
    result_pointer: Dict[str, Any] = Field(default_factory=dict)
    prev_hash: str = ""
    entry_hash: str = ""


class ChainVerificationResult(BaseModel):
    """Result of verifying the SHA-256 hash chain from the Genesis Anchor."""

    valid: bool
    checked_count: int = 0
    anchor_seq: int = 0
    anchor_hash: str = "GENESIS"
    head_seq: int = 0
    head_hash: str = "GENESIS"
    broken_at_seq: Optional[int] = None
    reason: Optional[str] = None


class RetentionResult(BaseModel):
    """Result of an anchor-preserving audit archival/retention run."""

    archived_count: int = 0
    deleted_count: int = 0
    archive_path: Optional[str] = None
    new_anchor_seq: int = 0
    new_anchor_hash: str = "GENESIS"


def _compute_entry_hash(
    *,
    seq: int,
    ts: float,
    event_type: str,
    session_id: Optional[str],
    principal_id: str,
    role: str,
    tenant_id: Optional[str],
    action: str,
    outcome: str,
    input_summary: str,
    params_sanitized: Dict[str, Any],
    result_pointer: Dict[str, Any],
    prev_hash: str,
) -> str:
    """Compute canonical SHA-256 hash over all entry fields and prev_hash."""
    payload = {
        "seq": seq,
        "ts": ts,
        "event_type": event_type,
        "session_id": session_id,
        "principal_id": principal_id,
        "role": role,
        "tenant_id": tenant_id,
        "action": action,
        "outcome": outcome,
        "input_summary": input_summary,
        "params_sanitized": params_sanitized,
        "result_pointer": result_pointer,
        "prev_hash": prev_hash,
    }
    canonical = json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def _resolve_audit_defaults() -> Tuple[bool, int]:
    """Read audit enabled flag and summary_max_chars from governance policy."""
    try:
        audit_cfg = get_governance_policy().audit
        return bool(audit_cfg.enabled), int(audit_cfg.summary_max_chars)
    except Exception:
        return True, _DEFAULT_SUMMARY_MAX_CHARS


def _resolve_retention_days() -> int:
    """Read audit retention_days from governance policy."""
    try:
        return max(0, int(get_governance_policy().audit.retention_days))
    except Exception:
        return _DEFAULT_RETENTION_DAYS


class AuditTrail:
    """Thread-safe, tamper-evident SQLite WAL audit trail with bounded async queue."""

    def __init__(
        self,
        db_path: Union[str, Path] = _DEFAULT_DB_PATH,
        *,
        max_queue_size: int = 4096,
        summary_max_chars: Optional[int] = None,
        enabled: Optional[bool] = None,
    ) -> None:
        self._db_path = Path(db_path)
        self._db_path.parent.mkdir(parents=True, exist_ok=True)

        policy_enabled, policy_max_chars = _resolve_audit_defaults()
        self._enabled = policy_enabled if enabled is None else bool(enabled)
        self._summary_max_chars = (
            policy_max_chars if summary_max_chars is None else max(1, int(summary_max_chars))
        )

        self._write_lock = threading.Lock()
        self._queue: queue.Queue[Tuple[str, Any]] = queue.Queue(maxsize=max(1, max_queue_size))
        self._closed = False
        self._dropped_count = 0

        self._conn = sqlite3.connect(str(self._db_path), check_same_thread=False)
        self._init_schema()
        self._last_seq, self._last_hash = self._load_tail_locked()

        self._writer_thread = threading.Thread(
            target=self._writer_loop,
            name="audit-trail-writer",
            daemon=True,
        )
        self._writer_thread.start()

    @property
    def db_path(self) -> Path:
        return self._db_path

    def _init_schema(self) -> None:
        with self._write_lock:
            self._conn.execute("PRAGMA journal_mode=WAL;")
            self._conn.execute("PRAGMA synchronous=NORMAL;")
            self._conn.execute(
                """
                CREATE TABLE IF NOT EXISTS audit_meta (
                    key TEXT PRIMARY KEY,
                    value TEXT NOT NULL
                );
                """
            )
            self._conn.execute(
                "INSERT OR IGNORE INTO audit_meta (key, value) VALUES ('anchor_seq', '0');"
            )
            self._conn.execute(
                "INSERT OR IGNORE INTO audit_meta (key, value) VALUES ('anchor_hash', 'GENESIS');"
            )
            self._conn.execute(
                """
                CREATE TABLE IF NOT EXISTS audit_entries (
                    seq INTEGER PRIMARY KEY,
                    ts REAL NOT NULL,
                    event_type TEXT NOT NULL,
                    session_id TEXT,
                    principal_id TEXT NOT NULL,
                    role TEXT NOT NULL,
                    tenant_id TEXT,
                    action TEXT NOT NULL,
                    outcome TEXT NOT NULL,
                    input_summary TEXT NOT NULL,
                    params_sanitized TEXT NOT NULL,
                    result_pointer TEXT NOT NULL,
                    prev_hash TEXT NOT NULL,
                    entry_hash TEXT NOT NULL
                );
                """
            )
            self._conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_audit_entries_session_seq "
                "ON audit_entries (session_id, seq);"
            )
            self._conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_audit_entries_ts ON audit_entries (ts);"
            )
            self._conn.commit()

    def _load_tail_locked(self) -> Tuple[int, str]:
        row = self._conn.execute(
            "SELECT seq, entry_hash FROM audit_entries ORDER BY seq DESC LIMIT 1"
        ).fetchone()
        if row is not None:
            return int(row[0]), str(row[1])
        meta = dict(self._conn.execute("SELECT key, value FROM audit_meta").fetchall())
        return int(meta.get("anchor_seq", "0")), str(meta.get("anchor_hash", "GENESIS"))

    def _sanitize_dict(self, data: Optional[Dict[str, Any]]) -> Dict[str, Any]:
        if not data:
            return {}
        sanitized = PIISanitizer.sanitize(data)
        return sanitized if isinstance(sanitized, dict) else {"value": sanitized}

    def _sanitize_summary(self, text: Optional[str]) -> str:
        if not text:
            return ""
        sanitized = str(PIISanitizer.sanitize(str(text)))
        if len(sanitized) > self._summary_max_chars:
            return sanitized[: self._summary_max_chars]
        return sanitized

    def record(
        self,
        *,
        event_type: str,
        action: str = "",
        outcome: str = "ok",
        session_id: Optional[str] = None,
        principal_id: str = "anonymous",
        role: str = "junior",
        tenant_id: Optional[str] = None,
        input_summary: str = "",
        params: Optional[Dict[str, Any]] = None,
        params_sanitized: Optional[Dict[str, Any]] = None,
        result_pointer: Optional[Dict[str, Any]] = None,
        ts: Optional[float] = None,
    ) -> None:
        """Sanitize and enqueue an audit entry; high-risk events fall back to sync write."""
        if not self._enabled or self._closed:
            return

        raw_params = params_sanitized if params_sanitized is not None else params
        pending = {
            "ts": float(ts if ts is not None else time.time()),
            "event_type": str(event_type),
            "session_id": session_id,
            "principal_id": str(principal_id or "anonymous"),
            "role": str(role or "junior"),
            "tenant_id": tenant_id,
            "action": str(action or ""),
            "outcome": str(outcome or "ok"),
            "input_summary": self._sanitize_summary(input_summary),
            "params_sanitized": self._sanitize_dict(raw_params),
            "result_pointer": self._sanitize_dict(result_pointer),
        }

        try:
            self._queue.put_nowait(("entry", pending))
        except queue.Full:
            if pending["event_type"] in HIGH_RISK_EVENTS:
                with self._write_lock:
                    self._write_entry_locked(pending)
            else:
                self._dropped_count += 1
                logger.warning(
                    "[AuditTrail] Queue full; dropped non-critical event={}",
                    pending["event_type"],
                )

    def _write_entry_locked(self, pending: Dict[str, Any]) -> None:
        if self._closed:
            return
        next_seq = self._last_seq + 1
        prev_hash = self._last_hash
        entry_hash = _compute_entry_hash(
            seq=next_seq,
            ts=pending["ts"],
            event_type=pending["event_type"],
            session_id=pending["session_id"],
            principal_id=pending["principal_id"],
            role=pending["role"],
            tenant_id=pending["tenant_id"],
            action=pending["action"],
            outcome=pending["outcome"],
            input_summary=pending["input_summary"],
            params_sanitized=pending["params_sanitized"],
            result_pointer=pending["result_pointer"],
            prev_hash=prev_hash,
        )
        self._conn.execute(
            """
            INSERT INTO audit_entries (
                seq, ts, event_type, session_id, principal_id, role, tenant_id,
                action, outcome, input_summary, params_sanitized, result_pointer,
                prev_hash, entry_hash
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                next_seq,
                pending["ts"],
                pending["event_type"],
                pending["session_id"],
                pending["principal_id"],
                pending["role"],
                pending["tenant_id"],
                pending["action"],
                pending["outcome"],
                pending["input_summary"],
                json.dumps(pending["params_sanitized"], sort_keys=True, ensure_ascii=False),
                json.dumps(pending["result_pointer"], sort_keys=True, ensure_ascii=False),
                prev_hash,
                entry_hash,
            ),
        )
        self._conn.commit()
        self._last_seq = next_seq
        self._last_hash = entry_hash

    def _writer_loop(self) -> None:
        while True:
            kind, payload = self._queue.get()
            try:
                if kind == "entry":
                    with self._write_lock:
                        self._write_entry_locked(payload)
                elif kind == "flush":
                    payload.set()
                elif kind == "stop":
                    payload.set()
                    break
            except Exception as exc:
                logger.error("[AuditTrail] Writer error: {}", exc)
                if kind in ("flush", "stop") and isinstance(payload, threading.Event):
                    payload.set()
            finally:
                self._queue.task_done()

    def flush(self, timeout: float = 5.0) -> bool:
        """Block until all currently queued audit entries are committed to SQLite."""
        if self._closed or not self._writer_thread.is_alive():
            return False
        done = threading.Event()
        self._queue.put(("flush", done), timeout=timeout)
        return done.wait(timeout=timeout)

    def close(self, timeout: float = 5.0) -> None:
        """Flush pending entries, stop the writer thread, and close the SQLite connection."""
        if self._closed:
            return
        if self._writer_thread.is_alive():
            done = threading.Event()
            try:
                self._queue.put(("stop", done), timeout=timeout)
                done.wait(timeout=timeout)
                self._writer_thread.join(timeout=timeout)
            except queue.Full:
                pass
        with self._write_lock:
            self._closed = True
            self._conn.close()

    def _row_to_entry(self, row: Tuple[Any, ...]) -> AuditEntry:
        return AuditEntry(
            seq=int(row[0]),
            ts=float(row[1]),
            event_type=str(row[2]),
            session_id=row[3],
            principal_id=str(row[4]),
            role=str(row[5]),
            tenant_id=row[6],
            action=str(row[7]),
            outcome=str(row[8]),
            input_summary=str(row[9]),
            params_sanitized=json.loads(row[10]) if row[10] else {},
            result_pointer=json.loads(row[11]) if row[11] else {},
            prev_hash=str(row[12]),
            entry_hash=str(row[13]),
        )

    def query_session(self, session_id: str, limit: int = 100) -> List[AuditEntry]:
        """Return audit entries for a session ordered by seq ASC."""
        with self._write_lock:
            rows = self._conn.execute(
                """
                SELECT seq, ts, event_type, session_id, principal_id, role, tenant_id,
                       action, outcome, input_summary, params_sanitized, result_pointer,
                       prev_hash, entry_hash
                FROM audit_entries
                WHERE session_id = ?
                ORDER BY seq ASC
                LIMIT ?
                """,
                (session_id, max(1, int(limit))),
            ).fetchall()
        return [self._row_to_entry(r) for r in rows]

    def verify_chain(self) -> ChainVerificationResult:
        """Verify the entire active SHA-256 chain starting from the Genesis Anchor."""
        with self._write_lock:
            meta = dict(self._conn.execute("SELECT key, value FROM audit_meta").fetchall())
            anchor_seq = int(meta.get("anchor_seq", "0"))
            anchor_hash = str(meta.get("anchor_hash", "GENESIS"))
            rows = self._conn.execute(
                """
                SELECT seq, ts, event_type, session_id, principal_id, role, tenant_id,
                       action, outcome, input_summary, params_sanitized, result_pointer,
                       prev_hash, entry_hash
                FROM audit_entries
                ORDER BY seq ASC
                """
            ).fetchall()

        expected_seq = anchor_seq + 1
        expected_prev_hash = anchor_hash
        checked = 0
        head_seq = anchor_seq
        head_hash = anchor_hash

        for row in rows:
            seq = int(row[0])
            if seq != expected_seq:
                return ChainVerificationResult(
                    valid=False,
                    checked_count=checked,
                    anchor_seq=anchor_seq,
                    anchor_hash=anchor_hash,
                    head_seq=head_seq,
                    head_hash=head_hash,
                    broken_at_seq=seq,
                    reason=f"seq gap: expected {expected_seq}, got {seq}",
                )

            prev_hash = str(row[12])
            if prev_hash != expected_prev_hash:
                return ChainVerificationResult(
                    valid=False,
                    checked_count=checked,
                    anchor_seq=anchor_seq,
                    anchor_hash=anchor_hash,
                    head_seq=head_seq,
                    head_hash=head_hash,
                    broken_at_seq=seq,
                    reason="prev_hash mismatch",
                )

            try:
                params_dict = json.loads(row[10]) if row[10] else {}
                pointer_dict = json.loads(row[11]) if row[11] else {}
            except json.JSONDecodeError as exc:
                return ChainVerificationResult(
                    valid=False,
                    checked_count=checked,
                    anchor_seq=anchor_seq,
                    anchor_hash=anchor_hash,
                    head_seq=head_seq,
                    head_hash=head_hash,
                    broken_at_seq=seq,
                    reason=f"corrupt JSON payload: {exc}",
                )

            expected_entry_hash = _compute_entry_hash(
                seq=seq,
                ts=float(row[1]),
                event_type=str(row[2]),
                session_id=row[3],
                principal_id=str(row[4]),
                role=str(row[5]),
                tenant_id=row[6],
                action=str(row[7]),
                outcome=str(row[8]),
                input_summary=str(row[9]),
                params_sanitized=params_dict,
                result_pointer=pointer_dict,
                prev_hash=prev_hash,
            )
            actual_entry_hash = str(row[13])
            if actual_entry_hash != expected_entry_hash:
                return ChainVerificationResult(
                    valid=False,
                    checked_count=checked,
                    anchor_seq=anchor_seq,
                    anchor_hash=anchor_hash,
                    head_seq=head_seq,
                    head_hash=head_hash,
                    broken_at_seq=seq,
                    reason="entry_hash mismatch",
                )

            checked += 1
            head_seq = seq
            head_hash = actual_entry_hash
            expected_prev_hash = actual_entry_hash
            expected_seq += 1

        return ChainVerificationResult(
            valid=True,
            checked_count=checked,
            anchor_seq=anchor_seq,
            anchor_hash=anchor_hash,
            head_seq=head_seq,
            head_hash=head_hash,
        )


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
                """
                SELECT seq, ts, event_type, session_id, principal_id, role, tenant_id,
                       action, outcome, input_summary, params_sanitized, result_pointer,
                       prev_hash, entry_hash
                FROM audit_entries
                ORDER BY seq ASC
                """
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
                "prev_anchor_seq": anchor_seq,
                "prev_anchor_hash": anchor_hash,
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


_AUDIT_TRAIL_LOCK = threading.Lock()
_AUDIT_TRAIL_INSTANCE: Optional[AuditTrail] = None


def get_audit_trail() -> AuditTrail:
    """Return the process-wide singleton AuditTrail instance."""
    global _AUDIT_TRAIL_INSTANCE
    if _AUDIT_TRAIL_INSTANCE is None:
        with _AUDIT_TRAIL_LOCK:
            if _AUDIT_TRAIL_INSTANCE is None:
                _AUDIT_TRAIL_INSTANCE = AuditTrail()
    return _AUDIT_TRAIL_INSTANCE
