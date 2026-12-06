"""
app/core/evaluation/trajectory.py
=================================
Full-lifecycle Quality Trajectory Ledger.

Persists every capability lifecycle event (MOUNT / UNMOUNT / MODIFY) and every
evaluation/runtime quality measurement in SQLite, automatically attributing
percentage-point metric changes to the exact capability changes that occurred
between consecutive trajectory points.
"""

from __future__ import annotations

import json
import os
import sqlite3
import uuid
from contextlib import closing
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

from cores.capabilities.registry import CapabilityChangeEvent, CapabilityRegistry


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _diff_snapshots(prev: Optional[Dict[str, Any]], curr: Dict[str, Any]) -> List[str]:
    """Compute human-readable capability changes between two snapshots."""
    if prev is None:
        return [f"+INITIAL {cid}@{curr.get('versions', {}).get(cid, '?')}" for cid in curr.get("enabled_ids", [])]

    prev_ids = set(prev.get("enabled_ids", []))
    curr_ids = set(curr.get("enabled_ids", []))
    prev_ver = prev.get("versions", {})
    curr_ver = curr.get("versions", {})
    prev_hash = prev.get("hashes", {})
    curr_hash = curr.get("hashes", {})

    changes: List[str] = []
    for cid in sorted(curr_ids - prev_ids):
        changes.append(f"+MOUNT {cid}@{curr_ver.get(cid, '?')}")
    for cid in sorted(prev_ids - curr_ids):
        changes.append(f"-UNMOUNT {cid}@{prev_ver.get(cid, '?')}")
    for cid in sorted(curr_ids & prev_ids):
        if curr_ver.get(cid) != prev_ver.get(cid) or curr_hash.get(cid) != prev_hash.get(cid):
            changes.append(
                f"~MODIFY {cid} ({prev_ver.get(cid, '?')}->{curr_ver.get(cid, '?')})"
            )
    return changes


def _compute_metric_deltas(prev: Optional[Dict[str, Any]], curr: Dict[str, Any]) -> Dict[str, Optional[float]]:
    if prev is None:
        return {}
    deltas: Dict[str, Optional[float]] = {}
    for rate_key, out_key in (
        ("task_completion_rate", "task_completion_delta_pp"),
        ("tool_first_pass_rate", "tool_first_pass_delta_pp"),
        ("hallucination_rate", "hallucination_delta_pp"),
    ):
        c_val = curr.get(rate_key)
        p_val = prev.get(rate_key)
        if c_val is not None and p_val is not None:
            deltas[out_key] = round((float(c_val) - float(p_val)) * 100.0, 2)

    for num_key, out_key in (
        ("ttft_p50_ms", "ttft_p50_delta_ms"),
        ("e2e_avg_ms", "e2e_avg_delta_ms"),
        ("total_tokens", "total_tokens_delta"),
        ("cost_usd", "cost_usd_delta"),
    ):
        c_val = curr.get(num_key)
        p_val = prev.get(num_key)
        if c_val is not None and p_val is not None:
            deltas[out_key] = round(float(c_val) - float(p_val), 6)

    p_cost = prev.get("cost_usd")
    c_cost = curr.get("cost_usd")
    if p_cost and c_cost is not None and float(p_cost) > 0:
        deltas["cost_delta_pct"] = round(((float(c_cost) - float(p_cost)) / float(p_cost)) * 100.0, 2)
    return deltas


class QualityTrajectoryStore:
    """SQLite-backed full-lifecycle quality trajectory and capability event ledger."""

    def __init__(self, db_path: str = "data/eval_history.db") -> None:
        self.db_path = db_path
        parent = os.path.dirname(os.path.abspath(db_path))
        if parent:
            os.makedirs(parent, exist_ok=True)
        self._init_schema()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.db_path, timeout=10.0)
        conn.row_factory = sqlite3.Row
        return conn

    def _init_schema(self) -> None:
        with closing(self._connect()) as conn, conn:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS capability_events (
                    event_id TEXT PRIMARY KEY,
                    timestamp TEXT NOT NULL,
                    capability_id TEXT NOT NULL,
                    action TEXT NOT NULL,
                    version TEXT NOT NULL,
                    config_hash TEXT NOT NULL,
                    reason TEXT NOT NULL,
                    enabled_snapshot_json TEXT NOT NULL
                )
                """
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS quality_trajectory_points (
                    point_id TEXT PRIMARY KEY,
                    timestamp TEXT NOT NULL,
                    source TEXT NOT NULL,
                    run_id TEXT,
                    suite_name TEXT NOT NULL,
                    capability_snapshot_json TEXT NOT NULL,
                    attributed_changes_json TEXT NOT NULL,
                    metrics_json TEXT NOT NULL,
                    deltas_vs_prev_json TEXT NOT NULL,
                    summary_text TEXT NOT NULL
                )
                """
            )
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_cap_events_ts ON capability_events(timestamp DESC)"
            )
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_traj_points_suite_ts ON quality_trajectory_points(suite_name, timestamp DESC)"
            )

    def record_capability_event(self, event: CapabilityChangeEvent) -> None:
        with closing(self._connect()) as conn, conn:
            conn.execute(
                """
                INSERT OR REPLACE INTO capability_events (
                    event_id, timestamp, capability_id, action, version,
                    config_hash, reason, enabled_snapshot_json
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    event.event_id,
                    event.timestamp,
                    event.capability_id,
                    event.action,
                    event.version,
                    event.config_hash,
                    event.reason,
                    json.dumps(event.enabled_snapshot, ensure_ascii=False),
                ),
            )

    def record_quality_point(
        self,
        *,
        source: str,
        suite_name: str,
        metrics: Dict[str, Any],
        run_id: Optional[str] = None,
        capability_snapshot: Optional[Dict[str, Any]] = None,
        timestamp: Optional[str] = None,
    ) -> Dict[str, Any]:
        snap = capability_snapshot if capability_snapshot is not None else CapabilityRegistry.snapshot().to_dict()
        ts = timestamp or _utc_now_iso()
        point_id = f"traj-{uuid.uuid4().hex[:10]}"

        with closing(self._connect()) as conn, conn:
            prev_row = conn.execute(
                """
                SELECT capability_snapshot_json, metrics_json
                FROM quality_trajectory_points
                WHERE suite_name = ?
                ORDER BY rowid DESC
                LIMIT 1
                """,
                (suite_name,),
            ).fetchone()

            prev_snap = json.loads(prev_row["capability_snapshot_json"]) if prev_row else None
            prev_metrics = json.loads(prev_row["metrics_json"]) if prev_row else None

            attributed_changes = _diff_snapshots(prev_snap, snap)
            deltas = _compute_metric_deltas(prev_metrics, metrics)

            parts = []
            if "task_completion_delta_pp" in deltas:
                val = deltas["task_completion_delta_pp"]
                parts.append(f"准确率 {val:+.2f}pp")
            if "cost_delta_pct" in deltas:
                parts.append(f"成本 {deltas['cost_delta_pct']:+.2f}%")
            if "e2e_avg_delta_ms" in deltas:
                parts.append(f"延迟 {deltas['e2e_avg_delta_ms']:+.1f}ms")
            change_desc = ", ".join(attributed_changes) if attributed_changes else "无能力变更"
            delta_desc = ", ".join(parts) if parts else "基线首条记录"
            summary = f"[{suite_name}] {change_desc} → {delta_desc}"

            conn.execute(
                """
                INSERT INTO quality_trajectory_points (
                    point_id, timestamp, source, run_id, suite_name,
                    capability_snapshot_json, attributed_changes_json,
                    metrics_json, deltas_vs_prev_json, summary_text
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    point_id,
                    ts,
                    source,
                    run_id,
                    suite_name,
                    json.dumps(snap, ensure_ascii=False),
                    json.dumps(attributed_changes, ensure_ascii=False),
                    json.dumps(metrics, ensure_ascii=False),
                    json.dumps(deltas, ensure_ascii=False),
                    summary,
                ),
            )

        return {
            "point_id": point_id,
            "timestamp": ts,
            "source": source,
            "run_id": run_id,
            "suite_name": suite_name,
            "capability_snapshot": snap,
            "attributed_changes": attributed_changes,
            "metrics": metrics,
            "deltas_vs_prev": deltas,
            "summary_text": summary,
        }

    def list_capability_events(self, limit: int = 100) -> List[Dict[str, Any]]:
        with closing(self._connect()) as conn:
            rows = conn.execute(
                "SELECT * FROM capability_events ORDER BY rowid DESC LIMIT ?",
                (limit,),
            ).fetchall()
        return [
            {
                "event_id": r["event_id"],
                "timestamp": r["timestamp"],
                "capability_id": r["capability_id"],
                "action": r["action"],
                "version": r["version"],
                "config_hash": r["config_hash"],
                "reason": r["reason"],
                "enabled_snapshot": json.loads(r["enabled_snapshot_json"]),
            }
            for r in rows
        ]

    def list_quality_points(self, *, suite_name: Optional[str] = None, limit: int = 100) -> List[Dict[str, Any]]:
        query = "SELECT * FROM quality_trajectory_points"
        params: List[Any] = []
        if suite_name:
            query += " WHERE suite_name = ?"
            params.append(suite_name)
        query += " ORDER BY rowid DESC LIMIT ?"
        params.append(limit)
        with closing(self._connect()) as conn:
            rows = conn.execute(query, params).fetchall()
        return [
            {
                "point_id": r["point_id"],
                "timestamp": r["timestamp"],
                "source": r["source"],
                "run_id": r["run_id"],
                "suite_name": r["suite_name"],
                "capability_snapshot": json.loads(r["capability_snapshot_json"]),
                "attributed_changes": json.loads(r["attributed_changes_json"]),
                "metrics": json.loads(r["metrics_json"]),
                "deltas_vs_prev": json.loads(r["deltas_vs_prev_json"]),
                "summary_text": r["summary_text"],
            }
            for r in rows
        ]

    def get_trajectory_timeline(self, *, suite_name: Optional[str] = None, limit: int = 100) -> Dict[str, Any]:
        """Return unified chronological trajectory of capability changes and quality points."""
        points = self.list_quality_points(suite_name=suite_name, limit=limit)
        events = self.list_capability_events(limit=limit)
        timeline = [
            {"kind": "quality_point", **p} for p in points
        ] + [
            {"kind": "capability_event", **e} for e in events
        ]
        timeline.sort(key=lambda item: item["timestamp"], reverse=True)
        return {
            "total_points": len(points),
            "total_events": len(events),
            "timeline": timeline[:limit],
        }
