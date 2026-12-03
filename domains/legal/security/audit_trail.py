"""
domains/legal/security/audit_trail.py
=====================================
防篡改哈希链合规审计日志 (Tamper-Evident SHA-256 Hash-Chained Audit Trail)：
为每一次法律推理、文档解析、红线导出、PII 脱敏与越权拦截记录不可抵赖的区块链式哈希链日志，
任何人工修改或删除历史记录的行为都会被 verify_chain() 精确定位到篡改序号。
"""

from __future__ import annotations

import hashlib
import json
import os
import sqlite3
import threading
from datetime import datetime, timezone
from typing import List, Optional

from pydantic import BaseModel, Field

_GENESIS_HASH = "GENESIS"
_DEFAULT_TRAIL_DB = "data/history/legal_audit_trail.db"


class LegalAuditEntry(BaseModel):
    """单条防篡改法律合规审计记录。"""

    seq: int
    timestamp: str
    tenant_id: str = "default"
    user_id: str = "default"
    session_id: str = ""
    action: str
    cause_of_action: str = ""
    pii_redacted_count: int = 0
    citation_ids: List[str] = Field(default_factory=list)
    abolished_warnings: List[str] = Field(default_factory=list)
    status: str = "OK"
    detail: str = ""
    prev_hash: str
    entry_hash: str


class ChainVerificationResult(BaseModel):
    """审计链完整性校验结果。"""

    valid: bool
    total_entries: int
    broken_at_seq: Optional[int] = None
    reason: str = ""


def _compute_entry_hash(
    *,
    prev_hash: str,
    seq: int,
    timestamp: str,
    tenant_id: str,
    user_id: str,
    session_id: str,
    action: str,
    cause_of_action: str,
    pii_redacted_count: int,
    citation_ids_json: str,
    abolished_warnings_json: str,
    status: str,
    detail: str,
) -> str:
    payload = "|".join(
        [
            prev_hash,
            str(seq),
            timestamp,
            tenant_id,
            user_id,
            session_id,
            action,
            cause_of_action,
            str(pii_redacted_count),
            citation_ids_json,
            abolished_warnings_json,
            status,
            detail,
        ]
    )
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


class LegalAuditTrail:
    """线程安全 SQLite 持久化防篡改审计账本。"""

    def __init__(self, db_path: Optional[str] = None) -> None:
        self.db_path = db_path or os.getenv("LEGAL_AUDIT_TRAIL_DB") or _DEFAULT_TRAIL_DB
        self._lock = threading.Lock()
        self._ensure_schema()

    def _connect(self) -> sqlite3.Connection:
        parent = os.path.dirname(os.path.abspath(self.db_path))
        if parent:
            os.makedirs(parent, exist_ok=True)
        conn = sqlite3.connect(self.db_path, timeout=10.0)
        conn.row_factory = sqlite3.Row
        return conn

    def _ensure_schema(self) -> None:
        with self._lock:
            conn = self._connect()
            try:
                conn.execute(
                    """
                    CREATE TABLE IF NOT EXISTS legal_audit_entries (
                        seq INTEGER PRIMARY KEY AUTOINCREMENT,
                        timestamp TEXT NOT NULL,
                        tenant_id TEXT NOT NULL,
                        user_id TEXT NOT NULL,
                        session_id TEXT NOT NULL,
                        action TEXT NOT NULL,
                        cause_of_action TEXT NOT NULL,
                        pii_redacted_count INTEGER NOT NULL DEFAULT 0,
                        citation_ids_json TEXT NOT NULL,
                        abolished_warnings_json TEXT NOT NULL,
                        status TEXT NOT NULL,
                        detail TEXT NOT NULL,
                        prev_hash TEXT NOT NULL,
                        entry_hash TEXT NOT NULL
                    )
                    """
                )
                conn.commit()
            finally:
                conn.close()

    def record(
        self,
        *,
        action: str,
        tenant_id: Optional[str] = None,
        user_id: Optional[str] = None,
        session_id: str = "",
        cause_of_action: str = "",
        pii_redacted_count: int = 0,
        citation_ids: Optional[List[str]] = None,
        abolished_warnings: Optional[List[str]] = None,
        status: str = "OK",
        detail: str = "",
    ) -> LegalAuditEntry:
        """追加写入一条链接前序哈希的不可抵赖审计记录。"""
        ts = datetime.now(timezone.utc).isoformat()
        eff_tenant = (tenant_id or "").strip() or "default"
        eff_user = (user_id or "").strip() or "default"
        cids = list(citation_ids or [])
        abols = list(abolished_warnings or [])
        cids_json = json.dumps(cids, ensure_ascii=False)
        abols_json = json.dumps(abols, ensure_ascii=False)
        clean_detail = (detail or "")[:400]

        with self._lock:
            conn = self._connect()
            try:
                last_row = conn.execute(
                    "SELECT entry_hash FROM legal_audit_entries ORDER BY seq DESC LIMIT 1"
                ).fetchone()
                prev_hash = str(last_row["entry_hash"]) if last_row else _GENESIS_HASH

                cur = conn.execute(
                    """
                    INSERT INTO legal_audit_entries (
                        timestamp, tenant_id, user_id, session_id, action, cause_of_action,
                        pii_redacted_count, citation_ids_json, abolished_warnings_json,
                        status, detail, prev_hash, entry_hash
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        ts, eff_tenant, eff_user, session_id, action, cause_of_action,
                        int(pii_redacted_count), cids_json, abols_json,
                        status, clean_detail, prev_hash, "",
                    ),
                )
                seq = int(cur.lastrowid)
                entry_hash = _compute_entry_hash(
                    prev_hash=prev_hash,
                    seq=seq,
                    timestamp=ts,
                    tenant_id=eff_tenant,
                    user_id=eff_user,
                    session_id=session_id,
                    action=action,
                    cause_of_action=cause_of_action,
                    pii_redacted_count=int(pii_redacted_count),
                    citation_ids_json=cids_json,
                    abolished_warnings_json=abols_json,
                    status=status,
                    detail=clean_detail,
                )
                conn.execute(
                    "UPDATE legal_audit_entries SET entry_hash = ? WHERE seq = ?",
                    (entry_hash, seq),
                )
                conn.commit()
            finally:
                conn.close()

        return LegalAuditEntry(
            seq=seq,
            timestamp=ts,
            tenant_id=eff_tenant,
            user_id=eff_user,
            session_id=session_id,
            action=action,
            cause_of_action=cause_of_action,
            pii_redacted_count=int(pii_redacted_count),
            citation_ids=cids,
            abolished_warnings=abols,
            status=status,
            detail=clean_detail,
            prev_hash=prev_hash,
            entry_hash=entry_hash,
        )

    def query(
        self,
        *,
        tenant_id: Optional[str] = None,
        user_id: Optional[str] = None,
        limit: int = 50,
    ) -> List[LegalAuditEntry]:
        """按租户与经办用户隔离检索最新审计日志。"""
        clauses: List[str] = []
        params: List[object] = []
        if tenant_id and tenant_id.strip():
            clauses.append("tenant_id = ?")
            params.append(tenant_id.strip())
        if user_id and user_id.strip():
            clauses.append("user_id = ?")
            params.append(user_id.strip())

        where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        lim = max(1, min(int(limit), 200))
        params.append(lim)

        with self._lock:
            conn = self._connect()
            try:
                rows = conn.execute(
                    f"SELECT * FROM legal_audit_entries {where_sql} ORDER BY seq DESC LIMIT ?",
                    params,
                ).fetchall()
            finally:
                conn.close()

        return [
            LegalAuditEntry(
                seq=int(r["seq"]),
                timestamp=str(r["timestamp"]),
                tenant_id=str(r["tenant_id"]),
                user_id=str(r["user_id"]),
                session_id=str(r["session_id"]),
                action=str(r["action"]),
                cause_of_action=str(r["cause_of_action"]),
                pii_redacted_count=int(r["pii_redacted_count"]),
                citation_ids=json.loads(str(r["citation_ids_json"])),
                abolished_warnings=json.loads(str(r["abolished_warnings_json"])),
                status=str(r["status"]),
                detail=str(r["detail"]),
                prev_hash=str(r["prev_hash"]),
                entry_hash=str(r["entry_hash"]),
            )
            for r in rows
        ]

    def verify_chain(self) -> ChainVerificationResult:
        """从创世节点顺序校验整条审计哈希链的连续性与防篡改完整性。"""
        with self._lock:
            conn = self._connect()
            try:
                rows = conn.execute("SELECT * FROM legal_audit_entries ORDER BY seq ASC").fetchall()
            finally:
                conn.close()

        expected_prev = _GENESIS_HASH
        for r in rows:
            seq = int(r["seq"])
            if str(r["prev_hash"]) != expected_prev:
                return ChainVerificationResult(
                    valid=False,
                    total_entries=len(rows),
                    broken_at_seq=seq,
                    reason=f"审计链第 {seq} 条记录前序哈希断裂（疑似前序记录被删除或替换）",
                )
            recomputed = _compute_entry_hash(
                prev_hash=str(r["prev_hash"]),
                seq=seq,
                timestamp=str(r["timestamp"]),
                tenant_id=str(r["tenant_id"]),
                user_id=str(r["user_id"]),
                session_id=str(r["session_id"]),
                action=str(r["action"]),
                cause_of_action=str(r["cause_of_action"]),
                pii_redacted_count=int(r["pii_redacted_count"]),
                citation_ids_json=str(r["citation_ids_json"]),
                abolished_warnings_json=str(r["abolished_warnings_json"]),
                status=str(r["status"]),
                detail=str(r["detail"]),
            )
            if recomputed != str(r["entry_hash"]):
                return ChainVerificationResult(
                    valid=False,
                    total_entries=len(rows),
                    broken_at_seq=seq,
                    reason=f"审计链第 {seq} 条记录内容摘要校验失败（疑似字段被非法篡改）",
                )
            expected_prev = recomputed

        return ChainVerificationResult(
            valid=True,
            total_entries=len(rows),
            broken_at_seq=None,
            reason="SHA-256 审计哈希链完整无篡改",
        )


legal_audit_trail = LegalAuditTrail()
