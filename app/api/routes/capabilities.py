"""
app/api/routes/capabilities.py
==============================
REST endpoints for hot-pluggable Agent Capabilities:
- List / Mount / Unmount / Modify capabilities
- Run isolated per-capability tests
- Run Mounted vs Unmounted A/B diff comparisons
- Query full-lifecycle quality trajectory timeline & runtime checkpoints
"""

from __future__ import annotations

from typing import Any, Dict, List, Optional

from fastapi import APIRouter, HTTPException, Query
from pydantic import BaseModel, Field

from app.api.envelope import ResponseEnvelope
from app.core.evaluation.capability_eval import (
    run_capability_ab_comparison,
    run_isolated_capability_test,
)
from app.core.evaluation.telemetry import runtime_telemetry_ring
from app.core.evaluation.trajectory import QualityTrajectoryStore
from cores.capabilities.builtin_funnel import register_builtin_capabilities
from cores.capabilities.registry import CapabilityRegistry

router = APIRouter(prefix="/api", tags=["Capabilities & Trajectory"])


def _ensure_initialized() -> QualityTrajectoryStore:
    register_builtin_capabilities()
    return QualityTrajectoryStore()


class CapabilityActionRequest(BaseModel):
    reason: str = Field(default="api request")
    version: Optional[str] = None
    config_hash: Optional[str] = None


class CapabilityCasesRequest(BaseModel):
    cases: List[Dict[str, Any]] = Field(default_factory=list)
    suite_name: Optional[str] = None


@router.get("/capabilities")
async def list_capabilities():
    """List all registered capabilities, mount status, and active snapshot."""
    _ensure_initialized()
    return ResponseEnvelope.success(
        capabilities=CapabilityRegistry.list_capabilities(),
        snapshot=CapabilityRegistry.snapshot().to_dict(),
    )


@router.post("/capabilities/{capability_id}/mount")
async def mount_capability(capability_id: str, body: CapabilityActionRequest = CapabilityActionRequest()):
    """Mount a capability and record lifecycle event in QualityTrajectoryStore."""
    store = _ensure_initialized()
    try:
        event = CapabilityRegistry.mount(capability_id, reason=body.reason)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    store.record_capability_event(event)
    return ResponseEnvelope.success(event=event.to_dict(), snapshot=CapabilityRegistry.snapshot().to_dict())


@router.post("/capabilities/{capability_id}/unmount")
async def unmount_capability(capability_id: str, body: CapabilityActionRequest = CapabilityActionRequest()):
    """Unmount a capability and record lifecycle event in QualityTrajectoryStore."""
    store = _ensure_initialized()
    try:
        event = CapabilityRegistry.unmount(capability_id, reason=body.reason)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    store.record_capability_event(event)
    return ResponseEnvelope.success(event=event.to_dict(), snapshot=CapabilityRegistry.snapshot().to_dict())


@router.post("/capabilities/{capability_id}/test-isolated")
async def test_capability_isolated(capability_id: str, body: CapabilityCasesRequest):
    """Run an isolated test on a single capability and record trajectory point."""
    store = _ensure_initialized()
    try:
        result = await run_isolated_capability_test(capability_id, body.cases, trajectory_store=store)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    return ResponseEnvelope.success(**result)


@router.post("/capabilities/{capability_id}/ab-compare")
async def ab_compare_capability(capability_id: str, body: CapabilityCasesRequest):
    """Compare Unmounted vs Mounted performance & cost for a capability."""
    store = _ensure_initialized()
    try:
        result = await run_capability_ab_comparison(
            capability_id,
            body.cases,
            suite_name=body.suite_name,
            trajectory_store=store,
        )
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    return ResponseEnvelope.success(**result)


@router.get("/trajectory/timeline")
async def get_quality_trajectory_timeline(
    suite_name: Optional[str] = Query(default=None),
    limit: int = Query(default=100, ge=1, le=500),
):
    """Return full-lifecycle timeline of capability changes and attributed quality points."""
    store = _ensure_initialized()
    data = store.get_trajectory_timeline(suite_name=suite_name, limit=limit)
    return ResponseEnvelope.success(**data)


@router.post("/trajectory/runtime-checkpoint")
async def checkpoint_runtime_telemetry(suite_name: str = Query(default="runtime:production")):
    """Snapshot live runtime telemetry into the quality trajectory ledger."""
    store = _ensure_initialized()
    snap = runtime_telemetry_ring.get_snapshot()
    samples = snap.get("recent_samples", [])
    metrics = {
        "total_samples": snap.get("sample_count", 0),
        "ttft_p50_ms": snap.get("ttft_p50_ms"),
        "e2e_avg_ms": snap.get("e2e_avg_ms"),
        "tool_first_pass_rate": snap.get("tool_success_rate"),
        "total_tokens": sum(int(s.get("total_tokens", 0)) for s in samples),
    }
    point = store.record_quality_point(source="runtime", suite_name=suite_name, metrics=metrics)
    return ResponseEnvelope.success(trajectory_point=point)
