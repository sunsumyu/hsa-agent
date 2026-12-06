"""
app/core/evaluation/capability_eval.py
======================================
Isolated capability testing and Mount-vs-Unmount A/B regression comparison.
Every run automatically records into QualityTrajectoryStore for full-lifecycle
metric attribution.
"""

from __future__ import annotations

import uuid
from typing import Any, Awaitable, Callable, Dict, List, Optional

from cores.capabilities.builtin_funnel import FunnelPipelineRunner
from cores.capabilities.registry import CapabilityRegistry
from app.core.evaluation.trajectory import QualityTrajectoryStore


def _aggregate_case_outcomes(case_results: List[Dict[str, Any]]) -> Dict[str, Any]:
    total = len(case_results)
    passed = sum(1 for c in case_results if c.get("passed"))
    handled = sum(1 for c in case_results if c.get("handled", True))
    avg_latency = round(sum(float(c.get("latency_ms", 0.0)) for c in case_results) / total, 2) if total else 0.0
    total_tokens = sum(int(c.get("total_tokens", 0)) for c in case_results)
    total_cost = round(sum(float(c.get("cost_usd", 0.0)) for c in case_results), 6)
    return {
        "total_cases": total,
        "passed_cases": passed,
        "handled_cases": handled,
        "task_completion_rate": round(passed / total, 4) if total else 0.0,
        "e2e_avg_ms": avg_latency,
        "total_tokens": total_tokens,
        "cost_usd": total_cost,
    }


async def run_isolated_capability_test(
    capability_id: str,
    cases: List[Dict[str, Any]],
    *,
    trajectory_store: Optional[QualityTrajectoryStore] = None,
) -> Dict[str, Any]:
    """Test a single capability plugin in complete isolation and record trajectory."""
    plugin = CapabilityRegistry.get(capability_id)
    if plugin is None:
        raise KeyError(f"Unknown capability '{capability_id}'")

    case_results = await plugin.evaluate_isolated(cases)
    metrics = _aggregate_case_outcomes(case_results)
    run_id = f"iso-{capability_id}-{uuid.uuid4().hex[:8]}"

    store = trajectory_store or QualityTrajectoryStore()
    traj_point = store.record_quality_point(
        source="isolated_capability",
        suite_name=f"isolated:{capability_id}",
        metrics=metrics,
        run_id=run_id,
        capability_snapshot={
            "enabled_ids": [capability_id],
            "versions": {capability_id: plugin.metadata.version},
            "hashes": {capability_id: plugin.metadata.config_hash},
        },
    )
    return {
        "run_id": run_id,
        "capability_id": capability_id,
        "metadata": {
            "name": plugin.metadata.name,
            "layer": plugin.metadata.layer,
            "version": plugin.metadata.version,
        },
        "metrics": metrics,
        "cases": case_results,
        "trajectory_point": traj_point,
    }


async def _evaluate_pipeline(
    cases: List[Dict[str, Any]],
    pipeline_fn: Callable[[Dict[str, Any]], Awaitable[Dict[str, Any]]],
) -> List[Dict[str, Any]]:
    results: List[Dict[str, Any]] = []
    for idx, case in enumerate(cases):
        cid = str(case.get("case_id") or f"ab-case-{idx + 1}")
        out = await pipeline_fn(case)
        expected = case.get("expected_intent") or case.get("expected_output")
        actual = out.get("intent") or out.get("output")
        passed = bool(out.get("handled", False)) if expected is None else (actual == expected)
        results.append(
            {
                "case_id": cid,
                "passed": passed,
                "handled": bool(out.get("handled", False)),
                "actual": actual,
                "expected": expected,
                "handled_by": out.get("handled_by"),
                "latency_ms": float(out.get("latency_ms", 0.0)),
                "total_tokens": int(out.get("total_tokens", 0)),
                "cost_usd": float(out.get("cost_usd", 0.0)),
            }
        )
    return results


async def run_capability_ab_comparison(
    capability_id: str,
    cases: List[Dict[str, Any]],
    *,
    suite_name: Optional[str] = None,
    pipeline_fn: Optional[Callable[[Dict[str, Any]], Awaitable[Dict[str, Any]]]] = None,
    trajectory_store: Optional[QualityTrajectoryStore] = None,
) -> Dict[str, Any]:
    """Compare Unmounted (baseline) vs Mounted (treatment) for a capability.

    Restores the original mount state of ``capability_id`` in ``finally``.
    """
    if CapabilityRegistry.get(capability_id) is None:
        raise KeyError(f"Unknown capability '{capability_id}'")

    fn = pipeline_fn or FunnelPipelineRunner.route
    store = trajectory_store or QualityTrajectoryStore()
    effective_suite = suite_name or f"ab:{capability_id}"
    was_mounted = CapabilityRegistry.is_mounted(capability_id)

    try:
        # 1. Baseline: Unmounted
        if CapabilityRegistry.is_mounted(capability_id):
            evt_unmount = CapabilityRegistry.unmount(capability_id, reason=f"A/B baseline ({effective_suite})")
            store.record_capability_event(evt_unmount)
        unmounted_cases = await _evaluate_pipeline(cases, fn)
        unmounted_metrics = _aggregate_case_outcomes(unmounted_cases)
        unmounted_snap = CapabilityRegistry.snapshot().to_dict()
        unmounted_run_id = f"ab-off-{capability_id}-{uuid.uuid4().hex[:8]}"
        unmounted_point = store.record_quality_point(
            source="ab_unmounted",
            suite_name=effective_suite,
            metrics=unmounted_metrics,
            run_id=unmounted_run_id,
            capability_snapshot=unmounted_snap,
        )

        # 2. Treatment: Mounted
        evt_mount = CapabilityRegistry.mount(capability_id, reason=f"A/B treatment ({effective_suite})")
        store.record_capability_event(evt_mount)
        mounted_cases = await _evaluate_pipeline(cases, fn)
        mounted_metrics = _aggregate_case_outcomes(mounted_cases)
        mounted_snap = CapabilityRegistry.snapshot().to_dict()
        mounted_run_id = f"ab-on-{capability_id}-{uuid.uuid4().hex[:8]}"
        mounted_point = store.record_quality_point(
            source="ab_mounted",
            suite_name=effective_suite,
            metrics=mounted_metrics,
            run_id=mounted_run_id,
            capability_snapshot=mounted_snap,
        )
    finally:
        # Restore original state cleanly
        if was_mounted and not CapabilityRegistry.is_mounted(capability_id):
            CapabilityRegistry.mount(capability_id, reason="A/B restore")
        elif not was_mounted and CapabilityRegistry.is_mounted(capability_id):
            CapabilityRegistry.unmount(capability_id, reason="A/B restore")

    unmounted_by_id = {c["case_id"]: c for c in unmounted_cases}
    mounted_by_id = {c["case_id"]: c for c in mounted_cases}
    improved_cases = [
        cid for cid, m in mounted_by_id.items() if m["passed"] and not unmounted_by_id[cid]["passed"]
    ]
    regressed_cases = [
        cid for cid, m in mounted_by_id.items() if not m["passed"] and unmounted_by_id[cid]["passed"]
    ]

    return {
        "capability_id": capability_id,
        "suite_name": effective_suite,
        "unmounted_run_id": unmounted_run_id,
        "mounted_run_id": mounted_run_id,
        "unmounted_metrics": unmounted_metrics,
        "mounted_metrics": mounted_metrics,
        "deltas": mounted_point["deltas_vs_prev"],
        "improved_cases": improved_cases,
        "regressed_cases": regressed_cases,
        "attribution_summary": mounted_point["summary_text"],
        "trajectory_points": [unmounted_point, mounted_point],
    }
