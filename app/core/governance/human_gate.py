"""Dual-channel HumanGate: graph interrupt approval & two-step HTTP confirmation."""

from __future__ import annotations

import hashlib
import hmac
import json
import secrets
import threading
import time
from dataclasses import dataclass
from typing import Any, Dict, Optional
from urllib.parse import urlencode

from fastapi import HTTPException, Request
from loguru import logger
from pydantic import BaseModel

from app.api.egress.audience import resolve_principal
from app.core.context.context import principal_context
from app.core.governance.policy_engine import HumanGateRule, get_governance_policy
from app.core.governance.principal import Principal

_ROLE_RANK: Dict[str, int] = {
    "junior": 1,
    "senior": 2,
    "admin": 3,
}

_APPROVE_KEYWORDS = frozenset(
    {
        "approve",
        "approved",
        "yes",
        "true",
        "1",
        "ok",
        "confirm",
        "confirmed",
        "同意",
        "通过",
        "确认",
        "放行",
        "是",
    }
)

_REJECT_OR_SKIP_KEYWORDS = frozenset(
    {
        "reject",
        "rejected",
        "deny",
        "denied",
        "no",
        "false",
        "0",
        "cancel",
        "abort",
        "skip",
        "跳过",
        "拒绝",
        "不同意",
        "驳回",
        "取消",
        "否",
    }
)


class ApprovalPromptPayload(BaseModel):
    action_id: str
    risk_reason: str
    summary: str
    min_role: str
    created_at: float
    expires_at: float


class ApprovalDecision(BaseModel):
    approved: bool
    decided_by: str
    decision_note: str = ""
    timed_out: bool = False


@dataclass
class ConfirmTokenRecord:
    token_id: str
    action_id: str
    user_id: str
    payload_hash: str
    expires_at: float
    consumed: bool = False


class ConfirmTokenError(Exception):
    """Raised when a confirmation token cannot be consumed."""

    def __init__(self, message: str, status_code: int = 409) -> None:
        super().__init__(message)
        self.status_code = status_code


def _safe_record_human_gate(
    *,
    action_id: str,
    outcome: str,
    principal: Optional[Principal],
    summary: str,
    params: Optional[Dict[str, Any]] = None,
    result_pointer: Optional[Dict[str, Any]] = None,
) -> None:
    """Safely record a human_gate audit event without breaking gate flow."""
    try:
        if not get_governance_policy().audit.enabled:
            return
        from app.core.governance.audit_trail import get_audit_trail

        get_audit_trail().record(
            event_type="human_gate",
            principal_id=principal.user_id if principal is not None else "anonymous",
            role=principal.role if principal is not None else "anonymous",
            tenant_id=principal.tenant_id if principal is not None else None,
            action=action_id,
            outcome=outcome,
            input_summary=summary,
            params_sanitized=params or {},
            result_pointer=result_pointer or {},
        )
    except Exception as exc:
        logger.debug("[HumanGate] Failed to record audit event: {}", exc)


class ConfirmTokenStore:
    """Thread-safe, single-use confirmation token store with TTL pruning."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._records: Dict[str, ConfirmTokenRecord] = {}

    def _prune_expired_locked(self, now: float) -> None:
        expired_ids = [tid for tid, rec in self._records.items() if now > rec.expires_at]
        for tid in expired_ids:
            self._records.pop(tid, None)

    def issue(
        self,
        *,
        action_id: str,
        principal: Principal,
        payload_hash: str,
        ttl_seconds: int = 300,
    ) -> ConfirmTokenRecord:
        now = time.time()
        token_id = secrets.token_urlsafe(24)
        record = ConfirmTokenRecord(
            token_id=token_id,
            action_id=action_id,
            user_id=principal.user_id,
            payload_hash=payload_hash,
            expires_at=now + ttl_seconds,
            consumed=False,
        )
        with self._lock:
            self._prune_expired_locked(now)
            self._records[token_id] = record
        _safe_record_human_gate(
            action_id=action_id,
            outcome="token_issued",
            principal=principal,
            summary=f"Confirm token issued for {action_id}",
            params={"action_id": action_id, "ttl_seconds": ttl_seconds, "payload_hash": payload_hash},
            result_pointer={"action_id": action_id, "payload_hash": payload_hash},
        )
        return record

    def consume(
        self,
        token_id: str,
        *,
        principal: Principal,
        payload_hash: str,
        expected_action_id: Optional[str] = None,
    ) -> ConfirmTokenRecord:
        now = time.time()
        with self._lock:
            record = self._records.get(token_id)
            if record is None:
                self._prune_expired_locked(now)
                _safe_record_human_gate(
                    action_id=expected_action_id or "unknown",
                    outcome="token_rejected",
                    principal=principal,
                    summary="Invalid or missing confirmation token",
                    params={"expected_action_id": expected_action_id, "status_code": 409},
                    result_pointer={"status_code": 409},
                )
                raise ConfirmTokenError("Invalid or missing confirmation token", status_code=409)

            if now > record.expires_at:
                self._records.pop(token_id, None)
                self._prune_expired_locked(now)
                _safe_record_human_gate(
                    action_id=record.action_id,
                    outcome="token_rejected",
                    principal=principal,
                    summary="Confirmation token has expired",
                    params={"expected_action_id": expected_action_id, "status_code": 409},
                    result_pointer={"status_code": 409},
                )
                raise ConfirmTokenError("Confirmation token has expired", status_code=409)

            if record.consumed:
                _safe_record_human_gate(
                    action_id=record.action_id,
                    outcome="token_rejected",
                    principal=principal,
                    summary="Confirmation token has already been consumed",
                    params={"expected_action_id": expected_action_id, "status_code": 409},
                    result_pointer={"status_code": 409},
                )
                raise ConfirmTokenError("Confirmation token has already been consumed", status_code=409)

            if record.user_id != principal.user_id:
                _safe_record_human_gate(
                    action_id=record.action_id,
                    outcome="token_rejected",
                    principal=principal,
                    summary="Confirmation token belongs to another user",
                    params={"expected_action_id": expected_action_id, "status_code": 403},
                    result_pointer={"status_code": 403},
                )
                raise ConfirmTokenError("Confirmation token belongs to another user", status_code=403)

            if expected_action_id is not None and record.action_id != expected_action_id:
                _safe_record_human_gate(
                    action_id=record.action_id,
                    outcome="token_rejected",
                    principal=principal,
                    summary="Confirmation token action mismatch",
                    params={"expected_action_id": expected_action_id, "status_code": 409},
                    result_pointer={"status_code": 409},
                )
                raise ConfirmTokenError("Confirmation token action mismatch", status_code=409)

            if not hmac.compare_digest(record.payload_hash, payload_hash):
                _safe_record_human_gate(
                    action_id=record.action_id,
                    outcome="token_rejected",
                    principal=principal,
                    summary="Request payload does not match confirmation token",
                    params={"expected_action_id": expected_action_id, "status_code": 409},
                    result_pointer={"status_code": 409},
                )
                raise ConfirmTokenError("Request payload does not match confirmation token", status_code=409)

            record.consumed = True
            self._prune_expired_locked(now)
            _safe_record_human_gate(
                action_id=record.action_id,
                outcome="token_consumed",
                principal=principal,
                summary=f"Confirm token consumed for {record.action_id}",
                params={"action_id": record.action_id, "payload_hash": payload_hash},
                result_pointer={"action_id": record.action_id, "payload_hash": payload_hash},
            )
            return record


class HumanGate:
    """Unified human-in-the-loop gate for graph interrupts and HTTP confirmations."""

    def __init__(self, token_store: Optional[ConfirmTokenStore] = None) -> None:
        self.token_store = token_store or ConfirmTokenStore()

    @staticmethod
    def role_rank(role: str) -> int:
        return _ROLE_RANK.get(str(role or "").strip().lower(), 0)

    def has_sufficient_role(self, principal_role: str, min_role: str) -> bool:
        return self.role_rank(principal_role) >= self.role_rank(min_role)

    @staticmethod
    def get_rule(action_id: str) -> Optional[HumanGateRule]:
        policy = get_governance_policy()
        for rule in policy.human_gates.rules:
            if rule.action_id == action_id:
                return rule
        return None

    def build_graph_payload(
        self,
        action_id: str,
        risk_reason: str,
        summary: str,
    ) -> ApprovalPromptPayload:
        policy = get_governance_policy()
        rule = self.get_rule(action_id)
        min_role = rule.min_role if rule is not None else "senior"
        ttl_seconds = rule.ttl_seconds if rule is not None else policy.human_gates.default_ttl_seconds
        now = time.time()
        return ApprovalPromptPayload(
            action_id=action_id,
            risk_reason=risk_reason,
            summary=summary,
            min_role=min_role,
            created_at=now,
            expires_at=now + ttl_seconds,
        )

    @staticmethod
    def _parse_resume_value(resume_value: Any) -> tuple[bool, str]:
        if isinstance(resume_value, bool):
            return resume_value, ("approved" if resume_value else "rejected")

        if isinstance(resume_value, dict):
            note = str(resume_value.get("note") or resume_value.get("decision_note") or "").strip()
            if "approved" in resume_value:
                approved = bool(resume_value["approved"])
                return approved, (note or ("approved" if approved else "rejected"))
            raw_text = str(
                resume_value.get("decision")
                or resume_value.get("action")
                or resume_value.get("reply")
                or ""
            ).strip()
            approved, parsed_note = HumanGate._parse_resume_value(raw_text)
            return approved, (note or parsed_note)

        text = str(resume_value or "").strip()
        if not text:
            return False, "empty"

        lower = text.lower()
        first_token = lower.replace(":", " ").replace("：", " ").split()[0]

        if first_token in _REJECT_OR_SKIP_KEYWORDS or any(k in lower for k in ("skip", "跳过", "拒绝", "不同意", "驳回", "取消")):
            return False, text

        if first_token in _APPROVE_KEYWORDS or any(k in lower for k in ("approve", "同意", "通过", "确认", "放行")):
            return True, text

        return False, text

    def evaluate_graph_resume(
        self,
        payload: ApprovalPromptPayload,
        resume_value: Any,
        principal: Optional[Principal] = None,
    ) -> ApprovalDecision:
        decider = principal.user_id if principal is not None else "anonymous"

        if time.time() > payload.expires_at:
            decision = ApprovalDecision(
                approved=False,
                decided_by=decider,
                decision_note="Approval request timed out",
                timed_out=True,
            )
        elif principal is None or not self.has_sufficient_role(principal.role, payload.min_role):
            decision = ApprovalDecision(
                approved=False,
                decided_by=decider,
                decision_note=f"Insufficient role: requires {payload.min_role}",
                timed_out=False,
            )
        else:
            approved, note = self._parse_resume_value(resume_value)
            decision = ApprovalDecision(
                approved=approved,
                decided_by=decider,
                decision_note=note,
                timed_out=False,
            )

        outcome = "approved" if decision.approved else ("timed_out" if decision.timed_out else "rejected")
        _safe_record_human_gate(
            action_id=payload.action_id,
            outcome=outcome,
            principal=principal,
            summary=f"Graph resume for {payload.action_id}: {decision.decision_note}",
            params={
                "action_id": payload.action_id,
                "min_role": payload.min_role,
                "timed_out": decision.timed_out,
            },
            result_pointer={
                "action_id": payload.action_id,
                "approved": decision.approved,
                "timed_out": decision.timed_out,
            },
        )
        return decision


human_gate = HumanGate()


def _compute_request_payload_hash(method: str, path: str, query_items: list[tuple[str, str]], body: bytes) -> str:
    canonical_query = urlencode(sorted(query_items))
    canonical_body = body
    if body:
        try:
            parsed = json.loads(body.decode("utf-8"))
            canonical_body = json.dumps(parsed, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
        except Exception:
            canonical_body = body

    material = f"{method.upper()}\n{path}\n{canonical_query}\n".encode("utf-8") + canonical_body
    return hashlib.sha256(material).hexdigest()


def require_human_confirm(action_id: str):
    """FastAPI dependency factory enforcing two-step X-Confirm-Token confirmation."""

    async def _dependency(request: Request) -> ConfirmTokenRecord:
        principal = principal_context.get()
        if principal is None:
            principal = resolve_principal(request)

        policy = get_governance_policy()
        rule = human_gate.get_rule(action_id)
        min_role = rule.min_role if rule is not None else "admin"
        ttl_seconds = rule.ttl_seconds if rule is not None else policy.human_gates.default_ttl_seconds

        if not human_gate.has_sufficient_role(principal.role, min_role):
            raise HTTPException(
                status_code=403,
                detail={
                    "ok": False,
                    "error": "insufficient_role",
                    "action_id": action_id,
                    "required_role": min_role,
                },
            )

        body = await request.body()
        payload_hash = _compute_request_payload_hash(
            request.method,
            request.url.path,
            list(request.query_params.multi_items()),
            body,
        )

        token = request.headers.get("X-Confirm-Token")
        if not token:
            record = human_gate.token_store.issue(
                action_id=action_id,
                principal=principal,
                payload_hash=payload_hash,
                ttl_seconds=ttl_seconds,
            )
            raise HTTPException(
                status_code=202,
                detail={
                    "ok": False,
                    "requires_confirmation": True,
                    "action_id": action_id,
                    "confirm_token": record.token_id,
                    "expires_at": record.expires_at,
                },
            )

        try:
            return human_gate.token_store.consume(
                token,
                principal=principal,
                payload_hash=payload_hash,
                expected_action_id=action_id,
            )
        except ConfirmTokenError as exc:
            raise HTTPException(
                status_code=exc.status_code,
                detail={
                    "ok": False,
                    "error": str(exc),
                    "action_id": action_id,
                },
            ) from exc

    return _dependency
