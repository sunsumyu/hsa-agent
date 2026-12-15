"""Governance policy management routes (ops-plane admin only)."""

from __future__ import annotations

from fastapi import APIRouter
from fastapi.responses import JSONResponse

from app.api.egress.policy import sync_domain_egress_policies, sync_governance_egress_routes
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
