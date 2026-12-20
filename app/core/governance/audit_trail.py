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
_DEFAULT_SUMMARY_MAX_CHARS = 500
_ENTRY_COLS = (
    "seq, ts, event_type, session_id, principal_id, role, tenant_id, "
    "action, outcome, input_summary, params_sanitized, result_pointer, prev_hash, entry_hash"
)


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

        self._conn = sqlite3.connect(str(self._db_path), timeout=10.0, check_same_thread=False)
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
            self._conn.execute("PRAGMA busy_timeout=10000;")
            current_mode = str(self._conn.execute("PRAGMA journal_mode;").fetchone()[0]).lower()
            if current_mode != "wal":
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

    def _refresh_chain_head_locked(self) -> None:
        """Reload the latest (seq, entry_hash) from SQLite after a cross-instance collision."""
        row = self._conn.execute(
            "SELECT seq, entry_hash FROM audit_entries ORDER BY seq DESC LIMIT 1"
        ).fetchone()
        if row is not None:
            self._last_seq = int(row[0])
            self._last_hash = str(row[1])

    def _write_entry_locked(self, pending: Dict[str, Any]) -> None:
        if self._closed:
            return
        max_attempts = 5
        for attempt in range(max_attempts):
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
            try:
                self._conn.execute(
                    "INSERT INTO audit_entries (" + _ENTRY_COLS + ") VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (
                        next_seq, pending["ts"], pending["event_type"], pending["session_id"],
                        pending["principal_id"], pending["role"], pending["tenant_id"],
                        pending["action"], pending["outcome"], pending["input_summary"],
                        json.dumps(pending["params_sanitized"], sort_keys=True, ensure_ascii=False),
                        json.dumps(pending["result_pointer"], sort_keys=True, ensure_ascii=False),
                        prev_hash, entry_hash,
                    ),
                )
                self._conn.commit()
                self._last_seq = next_seq
                self._last_hash = entry_hash
                return
            except sqlite3.IntegrityError:
                self._conn.rollback()
                self._refresh_chain_head_locked()
                if attempt >= max_attempts - 1:
                    raise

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
            except queue.Full as exc:
                logger.debug("[AuditTrail] Stop signal enqueue timed out: {}", exc)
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
                f"SELECT {_ENTRY_COLS} FROM audit_entries WHERE session_id = ? ORDER BY seq ASC LIMIT ?",
                (session_id, max(1, int(limit))),
            ).fetchall()
        return [self._row_to_entry(r) for r in rows]

    def _verify_entry_row(
        self,
        row: Tuple[Any, ...],
        *,
        expected_seq: int,
        expected_prev_hash: str,
        checked: int,
        anchor_seq: int,
        anchor_hash: str,
        head_seq: int,
        head_hash: str,
    ) -> Union[Tuple[int, str], ChainVerificationResult]:
        seq = int(row[0])

        def _fail(reason: str) -> ChainVerificationResult:
            return ChainVerificationResult(
                valid=False,
                checked_count=checked,
                anchor_seq=anchor_seq,
                anchor_hash=anchor_hash,
                head_seq=head_seq,
                head_hash=head_hash,
                broken_at_seq=seq,
                reason=reason,
            )

        if seq != expected_seq:
            return _fail(f"seq gap: expected {expected_seq}, got {seq}")

        prev_hash = str(row[12])
        if prev_hash != expected_prev_hash:
            return _fail("prev_hash mismatch")

        try:
            params_dict = json.loads(row[10]) if row[10] else {}
            pointer_dict = json.loads(row[11]) if row[11] else {}
        except json.JSONDecodeError as exc:
            return _fail(f"corrupt JSON payload: {exc}")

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
            return _fail("entry_hash mismatch")

        return seq, actual_entry_hash

    def verify_chain(self) -> ChainVerificationResult:
        """Verify the entire active SHA-256 chain starting from the Genesis Anchor."""
        with self._write_lock:
            meta = dict(self._conn.execute("SELECT key, value FROM audit_meta").fetchall())
            anchor_seq = int(meta.get("anchor_seq", "0"))
            anchor_hash = str(meta.get("anchor_hash", "GENESIS"))
            rows = self._conn.execute(
                f"SELECT {_ENTRY_COLS} FROM audit_entries ORDER BY seq ASC"
            ).fetchall()

        expected_seq = anchor_seq + 1
        expected_prev_hash = anchor_hash
        checked = 0
        head_seq = anchor_seq
        head_hash = anchor_hash

        for row in rows:
            outcome = self._verify_entry_row(
                row,
                expected_seq=expected_seq,
                expected_prev_hash=expected_prev_hash,
                checked=checked,
                anchor_seq=anchor_seq,
                anchor_hash=anchor_hash,
                head_seq=head_seq,
                head_hash=head_hash,
            )
            if isinstance(outcome, ChainVerificationResult):
                return outcome

            seq, actual_entry_hash = outcome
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


from app.core.governance.audit_retention import AuditRetentionJob, RetentionResult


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
