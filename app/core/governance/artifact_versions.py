"""Unified artifact versioning and SHA-256 verified rollback registry."""

from __future__ import annotations

import hashlib
import hmac
import json
import logging
import os
import re
import sqlite3
import threading
import time
from pathlib import Path
from typing import Any, Dict, List, Optional

import yaml
from pydantic import BaseModel, ConfigDict

from app.core.governance.policy_engine import (
    GovernancePolicy,
    PolicyEngine,
    PolicyValidationError,
    get_governance_policy,
)

logger = logging.getLogger(__name__)

VALID_ARTIFACT_TYPES = frozenset({"governance_policy", "routing_policy", "prompt", "experience_memory"})
_DEFAULT_SNAPSHOT_DIR = Path("data/history/artifact_snapshots")
_DEFAULT_MAX_VERSIONS = 30
_SAFE_SEGMENT_RE = re.compile(r"[^A-Za-z0-9._-]+")


class ArtifactIntegrityError(RuntimeError):
    """Raised when a snapshot fails SHA-256 verification or is missing/corrupt."""


class ArtifactNotFoundError(LookupError):
    """Raised when a requested artifact version does not exist in metadata."""


class ArtifactVersionRecord(BaseModel):
    """Immutable metadata record for a versioned governance or runtime artifact."""

    model_config = ConfigDict(frozen=True)

    version_id: str
    artifact_type: str
    artifact_id: str
    sha256: str
    snapshot_path: str
    created_by: str = "system"
    reason: str = ""
    created_at: float
    parent_version_id: Optional[str] = None


def _resolve_versioning_defaults() -> tuple[Path, int]:
    """Read snapshot_dir and max_versions_per_artifact from GovernancePolicy."""
    try:
        cfg = get_governance_policy().artifact_versioning
        return Path(cfg.snapshot_dir), max(1, int(cfg.max_versions_per_artifact))
    except Exception as exc:
        logger.debug("Using default artifact versioning config: %s", exc)
        return _DEFAULT_SNAPSHOT_DIR, _DEFAULT_MAX_VERSIONS


def _sanitize_segment(value: str) -> str:
    cleaned = _SAFE_SEGMENT_RE.sub("_", value.strip())
    return cleaned.strip("._") or "artifact"


def _atomic_write_bytes(target_path: Path, data: bytes) -> None:
    target_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = target_path.with_name(f".{target_path.name}.{os.getpid()}.{threading.get_ident()}.tmp")
    try:
        tmp_path.write_bytes(data)
        os.replace(tmp_path, target_path)
    except Exception:
        if tmp_path.exists():
            try:
                tmp_path.unlink()
            except OSError as cleanup_exc:
                logger.warning("Failed to remove temp file %s: %s", tmp_path, cleanup_exc)
        raise


def _row_to_record(row: sqlite3.Row) -> ArtifactVersionRecord:
    return ArtifactVersionRecord(
        version_id=row["version_id"],
        artifact_type=row["artifact_type"],
        artifact_id=row["artifact_id"],
        sha256=row["sha256"],
        snapshot_path=row["snapshot_path"],
        created_by=row["created_by"],
        reason=row["reason"],
        created_at=float(row["created_at"]),
        parent_version_id=row["parent_version_id"],
    )


def _encode_snapshot(artifact_type: str, artifact_id: str, content: Any) -> tuple[bytes, str]:
    envelope = {
        "artifact_type": artifact_type,
        "artifact_id": artifact_id,
        "content_type": "text" if isinstance(content, str) else "json",
        "content": content,
    }
    raw_bytes = json.dumps(envelope, ensure_ascii=False, indent=2).encode("utf-8")
    return raw_bytes, hashlib.sha256(raw_bytes).hexdigest()


class ArtifactVersionRegistry:
    """SQLite-indexed, SHA-256 verified snapshot store for critical artifacts."""

    def __init__(
        self,
        snapshot_dir: Optional[Path] = None,
        db_path: Optional[Path] = None,
        max_versions_per_artifact: Optional[int] = None,
    ) -> None:
        default_dir, default_max = _resolve_versioning_defaults()
        self._snapshot_dir = Path(snapshot_dir) if snapshot_dir is not None else default_dir
        self._snapshot_dir.mkdir(parents=True, exist_ok=True)
        self._db_path = Path(db_path) if db_path is not None else self._snapshot_dir / "artifact_versions.db"
        self._db_path.parent.mkdir(parents=True, exist_ok=True)
        self._max_versions = (
            max(1, int(max_versions_per_artifact))
            if max_versions_per_artifact is not None
            else default_max
        )
        self._lock = threading.Lock()
        self._init_db()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self._db_path), timeout=30.0)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL;")
        conn.execute("PRAGMA synchronous=NORMAL;")
        return conn

    def _init_db(self) -> None:
        with self._lock, self._connect() as conn:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS artifact_versions (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    seq INTEGER NOT NULL,
                    version_id TEXT NOT NULL,
                    artifact_type TEXT NOT NULL,
                    artifact_id TEXT NOT NULL,
                    sha256 TEXT NOT NULL,
                    snapshot_path TEXT NOT NULL,
                    created_by TEXT NOT NULL,
                    reason TEXT NOT NULL,
                    created_at REAL NOT NULL,
                    parent_version_id TEXT,
                    UNIQUE(artifact_type, artifact_id, version_id)
                )
                """
            )
            conn.execute(
                """
                CREATE INDEX IF NOT EXISTS idx_artifact_lookup
                ON artifact_versions (artifact_type, artifact_id, seq DESC)
                """
            )

    def save_snapshot(
        self,
        artifact_type: str,
        artifact_id: str,
        content: Any,
        created_by: str = "system",
        reason: str = "",
    ) -> ArtifactVersionRecord:
        """Persist an immutable snapshot file and record its SHA-256 metadata."""
        if artifact_type not in VALID_ARTIFACT_TYPES:
            raise ValueError(f"Unsupported artifact_type '{artifact_type}'")
        if not artifact_id:
            raise ValueError("artifact_id must be non-empty")

        raw_bytes, digest = _encode_snapshot(artifact_type, artifact_id, content)
        now = time.time()
        with self._lock, self._connect() as conn:
            latest = conn.execute(
                "SELECT seq, version_id FROM artifact_versions "
                "WHERE artifact_type = ? AND artifact_id = ? ORDER BY seq DESC LIMIT 1",
                (artifact_type, artifact_id),
            ).fetchone()
            next_seq = (int(latest["seq"]) + 1) if latest is not None else 1
            parent_version_id = latest["version_id"] if latest is not None else None
            version_id = f"v{next_seq}"
            snap_path = self._snapshot_dir / artifact_type / _sanitize_segment(artifact_id) / f"{version_id}.json"
            _atomic_write_bytes(snap_path, raw_bytes)
            conn.execute(
                "INSERT INTO artifact_versions "
                "(seq, version_id, artifact_type, artifact_id, sha256, snapshot_path, "
                "created_by, reason, created_at, parent_version_id) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (next_seq, version_id, artifact_type, artifact_id, digest, str(snap_path), created_by, reason, now, parent_version_id),
            )
            self._prune_old_versions_locked(conn, artifact_type, artifact_id)

        return ArtifactVersionRecord(
            version_id=version_id,
            artifact_type=artifact_type,
            artifact_id=artifact_id,
            sha256=digest,
            snapshot_path=str(snap_path),
            created_by=created_by,
            reason=reason,
            created_at=now,
            parent_version_id=parent_version_id,
        )

    def _prune_old_versions_locked(
        self, conn: sqlite3.Connection, artifact_type: str, artifact_id: str
    ) -> None:
        stale_rows = conn.execute(
            """
            SELECT id, snapshot_path FROM artifact_versions
            WHERE artifact_type = ? AND artifact_id = ?
            ORDER BY seq DESC
            LIMIT -1 OFFSET ?
            """,
            (artifact_type, artifact_id, self._max_versions),
        ).fetchall()
        if not stale_rows:
            return
        stale_ids = [(int(row["id"]),) for row in stale_rows]
        conn.executemany("DELETE FROM artifact_versions WHERE id = ?", stale_ids)
        for row in stale_rows:
            path = Path(row["snapshot_path"])
            if path.exists():
                try:
                    path.unlink()
                except OSError as exc:
                    logger.warning("Failed to prune snapshot file %s: %s", path, exc)

    def list_versions(self, artifact_type: str, artifact_id: str) -> List[ArtifactVersionRecord]:
        """Return version records for an artifact ordered newest-first."""
        with self._lock, self._connect() as conn:
            rows = conn.execute(
                """
                SELECT * FROM artifact_versions
                WHERE artifact_type = ? AND artifact_id = ?
                ORDER BY seq DESC, id DESC
                """,
                (artifact_type, artifact_id),
            ).fetchall()
        return [_row_to_record(row) for row in rows]

    def get_version(
        self, artifact_type: str, artifact_id: str, target_version: str
    ) -> ArtifactVersionRecord:
        """Fetch metadata for a specific version or raise ArtifactNotFoundError."""
        with self._lock, self._connect() as conn:
            row = conn.execute(
                """
                SELECT * FROM artifact_versions
                WHERE artifact_type = ? AND artifact_id = ? AND version_id = ?
                """,
                (artifact_type, artifact_id, target_version),
            ).fetchone()
        if row is None:
            raise ArtifactNotFoundError(
                f"Version '{target_version}' not found for {artifact_type}/{artifact_id}"
            )
        return _row_to_record(row)

    def load_snapshot_for_rollback(
        self, artifact_type: str, artifact_id: str, target_version: str
    ) -> Any:
        """Verify SHA-256 of the snapshot file and return its parsed content."""
        record = self.get_version(artifact_type, artifact_id, target_version)
        snap_path = Path(record.snapshot_path)
        if not snap_path.is_file():
            raise ArtifactIntegrityError(f"Snapshot file missing: {snap_path}")

        raw_bytes = snap_path.read_bytes()
        actual_sha256 = hashlib.sha256(raw_bytes).hexdigest()
        if not hmac.compare_digest(actual_sha256, record.sha256):
            raise ArtifactIntegrityError(
                f"SHA-256 mismatch for {artifact_type}/{artifact_id}@{target_version}: "
                f"expected {record.sha256}, got {actual_sha256}"
            )

        try:
            envelope = json.loads(raw_bytes.decode("utf-8"))
        except Exception as exc:
            raise ArtifactIntegrityError(f"Corrupt snapshot JSON {snap_path}: {exc}") from exc
        if not isinstance(envelope, dict) or "content" not in envelope:
            raise ArtifactIntegrityError(f"Invalid snapshot envelope in {snap_path}")
        return envelope["content"]

    def rollback_governance_policy(
        self,
        target_version: str,
        policy_path: Path | str,
        engine: PolicyEngine,
        *,
        artifact_id: str = "default",
    ) -> GovernancePolicy:
        """Verify snapshot SHA-256, validate via GovernancePolicy, atomically write & reload."""
        content = self.load_snapshot_for_rollback("governance_policy", artifact_id, target_version)
        try:
            if isinstance(content, str):
                parsed = yaml.safe_load(content) or {}
                yaml_text = content
            elif isinstance(content, dict):
                parsed = content
                yaml_text = yaml.safe_dump(content, sort_keys=False, allow_unicode=True)
            else:
                raise PolicyValidationError("Governance policy snapshot must be YAML string or mapping")
            GovernancePolicy.model_validate(parsed)
        except PolicyValidationError:
            raise
        except Exception as exc:
            raise PolicyValidationError(f"Invalid governance policy snapshot {target_version}: {exc}") from exc

        target_path = Path(policy_path)
        _atomic_write_bytes(target_path, yaml_text.encode("utf-8"))
        return engine.reload(target_path)

    def rollback_routing_policy(
        self,
        target_version: str,
        policy_path: Path | str,
        engine: Any,
        *,
        artifact_id: str = "default",
    ) -> Any:
        """Verify snapshot SHA-256, validate via RoutingPolicy, atomically write & reload."""
        from app.infra.routing_policy import RoutingPolicy, RoutingPolicyValidationError

        content = self.load_snapshot_for_rollback("routing_policy", artifact_id, target_version)
        try:
            if isinstance(content, str):
                parsed = yaml.safe_load(content) or {}
                yaml_text = content
            elif isinstance(content, dict):
                parsed = content
                yaml_text = yaml.safe_dump(content, sort_keys=False, allow_unicode=True)
            else:
                raise RoutingPolicyValidationError("Routing policy snapshot must be YAML string or mapping")
            RoutingPolicy.model_validate(parsed)
        except RoutingPolicyValidationError:
            raise
        except Exception as exc:
            raise RoutingPolicyValidationError(f"Invalid routing policy snapshot {target_version}: {exc}") from exc

        target_path = Path(policy_path)
        _atomic_write_bytes(target_path, yaml_text.encode("utf-8"))
        return engine.reload(target_path)


_REGISTRY: Optional[ArtifactVersionRegistry] = None
_REGISTRY_LOCK = threading.Lock()


def get_artifact_registry() -> ArtifactVersionRegistry:
    """Return the process-wide ArtifactVersionRegistry singleton."""
    global _REGISTRY
    if _REGISTRY is None:
        with _REGISTRY_LOCK:
            if _REGISTRY is None:
                _REGISTRY = ArtifactVersionRegistry()
    return _REGISTRY
