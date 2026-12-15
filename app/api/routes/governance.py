"""Governance policy management, circuit breaker ops, artifact rollback, and audit routes."""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Any, Dict

from fastapi import APIRouter, Depends, Query
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from app.api.egress.policy import sync_domain_egress_policies, sync_governance_egress_routes
from app.core.context.context import principal_context
from app.core.governance.artifact_versions import (
    VALID_ARTIFACT_TYPES,
    ArtifactIntegrityError,
    ArtifactNotFoundError,
    get_artifact_registry,
)
from app.core.governance.audit_trail import get_audit_trail
from app.core.governance.circuit_breaker import get_circuit_breakers
from app.core.governance.human_gate import require_human_confirm
from app.core.governance.policy_engine import PolicyValidationError, get_policy_engine

logger = logging.getLogger(__name__)

router = APIRouter()


class CircuitBreakerResetRequest(BaseModel):
    channel: str = Field(..., min_length=1)


class ArtifactRollbackRequest(BaseModel):
    artifact_type: str = Field(..., min_length=1)
    artifact_id: str = Field(default="default", min_length=1)
    target_version: str = Field(..., min_length=1)
    reason: str = Field(default="")


def _record_ops_audit(
    *,
    action: str,
    outcome: str,
    input_summary: str,
    params_sanitized: Dict[str, Any],
    result_pointer: Dict[str, Any],
) -> None:
    try:
        principal = principal_context.get()
        get_audit_trail().record(
            event_type="api_write",
            principal_id=getattr(principal, "user_id", "admin") if principal else "admin",
            role=getattr(principal, "role", "admin") if principal else "admin",
            tenant_id=getattr(principal, "tenant_id", None) if principal else None,
            action=action,
            outcome=outcome,
            input_summary=input_summary,
            params_sanitized=params_sanitized,
            result_pointer=result_pointer,
        )
    except Exception as exc:
        logger.debug("Failed to record governance ops audit (%s): %s", action, exc)


@router.post("/api/governance/policy/reload")
async def reload_governance_policy():
    """Atomically reload GovernancePolicy from YAML, sync egress planes, and save snapshot."""
    try:
        engine = get_policy_engine()
        policy = engine.reload()
        sync_governance_egress_routes()
        sync_domain_egress_policies()

        policy_path = getattr(engine, "_path", None)
        if policy_path is not None and Path(policy_path).is_file():
            snapshot_content: Any = Path(policy_path).read_text(encoding="utf-8")
        else:
            snapshot_content = policy.model_dump(mode="json")

        principal = principal_context.get()
        created_by = getattr(principal, "user_id", "admin") if principal else "admin"
        snapshot = get_artifact_registry().save_snapshot(
            artifact_type="governance_policy",
            artifact_id="default",
            content=snapshot_content,
            created_by=created_by,
            reason="policy_reload",
        )
        return {"ok": True, "version": policy.version, "snapshot_version": snapshot.version_id}
    except PolicyValidationError as exc:
        return JSONResponse(status_code=400, content={"ok": False, "error": str(exc)})


@router.post("/api/governance/circuit-breaker/reset")
async def reset_circuit_breaker(payload: CircuitBreakerResetRequest):
    """Manually reset a channel circuit breaker to CLOSED."""
    breakers = get_circuit_breakers()
    breakers.reset(payload.channel)
    snap = breakers.get(payload.channel).snapshot()
    return {
        "ok": True,
        "channel": payload.channel,
        "state": snap["state"],
        "snapshot": snap,
    }


@router.get("/api/governance/artifacts/{artifact_type}/{artifact_id}/versions")
async def list_artifact_versions(artifact_type: str, artifact_id: str):
    """List recorded version snapshots for a governance/runtime artifact."""
    if artifact_type not in VALID_ARTIFACT_TYPES:
        return JSONResponse(
            status_code=400,
            content={"ok": False, "error": f"Unsupported artifact_type '{artifact_type}'"},
        )
    versions = get_artifact_registry().list_versions(artifact_type, artifact_id)
    return {
        "ok": True,
        "artifact_type": artifact_type,
        "artifact_id": artifact_id,
        "count": len(versions),
        "versions": [item.model_dump() for item in versions],
    }


@router.post(
    "/api/governance/artifacts/rollback",
    dependencies=[Depends(require_human_confirm("artifact_rollback"))],
)
async def rollback_artifact(payload: ArtifactRollbackRequest):
    """Rollback a versioned artifact after SHA-256 verification and HumanGate confirmation."""
    if payload.artifact_type not in VALID_ARTIFACT_TYPES:
        return JSONResponse(
            status_code=400,
            content={"ok": False, "error": f"Unsupported artifact_type '{payload.artifact_type}'"},
        )

    registry = get_artifact_registry()
    summary = f"{payload.artifact_type}/{payload.artifact_id}@{payload.target_version}"
    params = {
        "artifact_type": payload.artifact_type,
        "artifact_id": payload.artifact_id,
        "target_version": payload.target_version,
        "reason": payload.reason,
    }

    try:
        detail: Dict[str, Any] = {}
        if payload.artifact_type == "governance_policy":
            engine = get_policy_engine()
            policy_path = getattr(engine, "_path", Path("configs/governance_policy.yaml"))
            reloaded = registry.rollback_governance_policy(
                target_version=payload.target_version,
                policy_path=policy_path,
                engine=engine,
                artifact_id=payload.artifact_id,
            )
            sync_governance_egress_routes()
            sync_domain_egress_policies()
            detail["version"] = reloaded.version
        else:
            registry.load_snapshot_for_rollback(
                payload.artifact_type,
                payload.artifact_id,
                payload.target_version,
            )
            detail["restored"] = True

        _record_ops_audit(
            action="artifact_rollback",
            outcome="ok",
            input_summary=summary,
            params_sanitized=params,
            result_pointer={"target_version": payload.target_version, **detail},
        )
        return {
            "ok": True,
            "artifact_type": payload.artifact_type,
            "artifact_id": payload.artifact_id,
            "target_version": payload.target_version,
            **detail,
        }
    except ArtifactIntegrityError as exc:
        _record_ops_audit(
            action="artifact_rollback",
            outcome="integrity_error",
            input_summary=summary,
            params_sanitized=params,
            result_pointer={"error": str(exc)},
        )
        return JSONResponse(status_code=409, content={"ok": False, "error": str(exc)})
    except ArtifactNotFoundError as exc:
        return JSONResponse(status_code=404, content={"ok": False, "error": str(exc)})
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
