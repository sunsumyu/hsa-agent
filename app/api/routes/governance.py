"""Governance policy management and audit replay/verify routes (ops-plane admin only)."""

from __future__ import annotations

from fastapi import APIRouter, Query
from fastapi.responses import JSONResponse

from app.api.egress.policy import sync_domain_egress_policies, sync_governance_egress_routes
from app.core.governance.audit_trail import get_audit_trail
from app.core.governance.policy_engine import PolicyValidationError, get_policy_engine

router = APIRouter()


@router.post("/api/governance/policy/reload")
async def reload_governance_policy():
    """Atomically reload GovernancePolicy from YAML and re-sync egress route planes."""
    try:
        policy = get_policy_engine().reload()
        sync_governance_egress_routes()
        sync_domain_egress_policies()
        return {"ok": True, "version": policy.version}
    except PolicyValidationError as exc:
        return JSONResponse(status_code=400, content={"ok": False, "error": str(exc)})


@router.get("/api/audit/replay")
async def replay_audit_session(
    session_id: str = Query(..., min_length=1),
    limit: int = Query(100, ge=1, le=1000),
):
    """Read-only admin replay of audit trail entries for a session."""
    trail = get_audit_trail()
    trail.flush()
    entries = trail.query_session(session_id, limit=limit)
    return {
        "ok": True,
        "session_id": session_id,
        "count": len(entries),
        "entries": [entry.model_dump() for entry in entries],
    }


@router.get("/api/audit/verify")
async def verify_audit_chain():
    """Verify the integrity of the SHA-256 hash-chained audit ledger."""
    trail = get_audit_trail()
    trail.flush()
    result = trail.verify_chain()
    return {
        "ok": True,
        **result.model_dump(),
    }
