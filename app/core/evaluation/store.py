"""
app/core/evaluation/store.py
============================
SQLite-backed persistence for evaluation runs, per-case diagnostics,
and Before/After regression diff comparison.
"""

from __future__ import annotations

import json
import os
import sqlite3
from contextlib import closing
from typing import Any, Dict, List, Optional

from app.core.evaluation.models import (
    CaseEvalMetrics,
    EvalAggregateMetrics,
    EvalGateThresholds,
    EvalRunDiff,
    EvalRunReport,
    EvalRunSummaryItem,
)


def _delta_opt(new_val: Optional[float], old_val: Optional[float]) -> Optional[float]:
    if new_val is None or old_val is None:
        return None
    return round(float(new_val) - float(old_val), 6)


class EvalHistoryStore:
    """Thread- and Windows-handle-safe SQLite store for evaluation history."""

    def __init__(self, db_path: str = "data/eval_history.db") -> None:
        self.db_path = db_path
        parent = os.path.dirname(os.path.abspath(db_path))
        if parent:
            os.makedirs(parent, exist_ok=True)
        self._init_schema()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.db_path, timeout=10.0)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys = ON")
        return conn

    def _init_schema(self) -> None:
        with closing(self._connect()) as conn, conn:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS eval_runs (
                    run_id TEXT PRIMARY KEY,
                    suite_name TEXT NOT NULL,
                    mode TEXT NOT NULL,
                    dataset_path TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    gate_passed INTEGER NOT NULL,
                    gate_failures_json TEXT NOT NULL,
                    thresholds_json TEXT NOT NULL,
                    summary_json TEXT NOT NULL
                )
                """
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS eval_case_results (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    run_id TEXT NOT NULL,
                    case_id TEXT NOT NULL,
                    passed INTEGER NOT NULL,
                    case_json TEXT NOT NULL,
                    FOREIGN KEY (run_id) REFERENCES eval_runs(run_id) ON DELETE CASCADE
                )
                """
            )
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_eval_runs_created ON eval_runs(created_at DESC)"
            )
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_eval_runs_suite ON eval_runs(suite_name)"
            )
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_eval_cases_run ON eval_case_results(run_id)"
            )

    def save_run(self, report: EvalRunReport) -> None:
        """Persist or replace an evaluation run and all its case records."""
        with closing(self._connect()) as conn, conn:
            conn.execute("DELETE FROM eval_runs WHERE run_id = ?", (report.run_id,))
            conn.execute(
                """
                INSERT INTO eval_runs (
                    run_id, suite_name, mode, dataset_path, created_at,
                    gate_passed, gate_failures_json, thresholds_json, summary_json
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    report.run_id,
                    report.suite_name,
                    report.mode,
                    report.dataset_path,
                    report.created_at,
                    1 if report.gate_passed else 0,
                    json.dumps(report.gate_failures, ensure_ascii=False),
                    report.thresholds.model_dump_json(),
                    report.summary.model_dump_json(),
                ),
            )
            conn.executemany(
                """
                INSERT INTO eval_case_results (run_id, case_id, passed, case_json)
                VALUES (?, ?, ?, ?)
                """,
                [
                    (
                        report.run_id,
                        case.case_id,
                        1 if case.passed else 0,
                        case.model_dump_json(),
                    )
                    for case in report.cases
                ],
            )

    def list_runs(
        self,
        limit: int = 30,
        suite_name: Optional[str] = None,
    ) -> List[EvalRunSummaryItem]:
        """List recent evaluation runs ordered by newest first."""
        safe_limit = max(1, min(200, int(limit)))
        query = (
            "SELECT run_id, suite_name, mode, dataset_path, created_at, gate_passed, summary_json "
            "FROM eval_runs"
        )
        params: List[Any] = []
        if suite_name:
            query += " WHERE suite_name = ?"
            params.append(suite_name)
        query += " ORDER BY created_at DESC, rowid DESC LIMIT ?"
        params.append(safe_limit)

        with closing(self._connect()) as conn:
            rows = conn.execute(query, params).fetchall()

        items: List[EvalRunSummaryItem] = []
        for row in rows:
            items.append(
                EvalRunSummaryItem(
                    run_id=row["run_id"],
                    suite_name=row["suite_name"],
                    mode=row["mode"],
                    dataset_path=row["dataset_path"],
                    created_at=row["created_at"],
                    gate_passed=bool(row["gate_passed"]),
                    summary=EvalAggregateMetrics.model_validate_json(row["summary_json"]),
                )
            )
        return items

    def get_run(self, run_id: str) -> Optional[EvalRunReport]:
        """Fetch a complete evaluation run report including per-case breakdown."""
        with closing(self._connect()) as conn:
            run_row = conn.execute(
                "SELECT * FROM eval_runs WHERE run_id = ?", (run_id,)
            ).fetchone()
            if run_row is None:
                return None
            case_rows = conn.execute(
                "SELECT case_json FROM eval_case_results WHERE run_id = ? ORDER BY id ASC",
                (run_id,),
            ).fetchall()

        cases = [CaseEvalMetrics.model_validate_json(r["case_json"]) for r in case_rows]
        return EvalRunReport(
            run_id=run_row["run_id"],
            suite_name=run_row["suite_name"],
            mode=run_row["mode"],
            dataset_path=run_row["dataset_path"],
            created_at=run_row["created_at"],
            thresholds=EvalGateThresholds.model_validate_json(run_row["thresholds_json"]),
            gate_passed=bool(run_row["gate_passed"]),
            gate_failures=json.loads(run_row["gate_failures_json"]),
            summary=EvalAggregateMetrics.model_validate_json(run_row["summary_json"]),
            cases=cases,
        )

    def delete_run(self, run_id: str) -> bool:
        """Delete an evaluation run and cascade-delete its case records."""
        with closing(self._connect()) as conn, conn:
            cur = conn.execute("DELETE FROM eval_runs WHERE run_id = ?", (run_id,))
            return cur.rowcount > 0

    def compare_runs(self, baseline_run_id: str, candidate_run_id: str) -> EvalRunDiff:
        """Compare candidate run against baseline run across all 5 dimensions."""
        base = self.get_run(baseline_run_id)
        if base is None:
            raise KeyError(f"基线评测记录不存在: {baseline_run_id}")
        cand = self.get_run(candidate_run_id)
        if cand is None:
            raise KeyError(f"候选评测记录不存在: {candidate_run_id}")

        bs, cs = base.summary, cand.summary
        deltas: Dict[str, Optional[float]] = {
            "task_completion_rate": _delta_opt(cs.task_completion_rate, bs.task_completion_rate),
            "tool_first_pass_rate": _delta_opt(cs.tool_first_pass_rate, bs.tool_first_pass_rate),
            "tool_final_success_rate": _delta_opt(cs.tool_final_success_rate, bs.tool_final_success_rate),
            "ttft_p50_ms": _delta_opt(cs.ttft_p50_ms, bs.ttft_p50_ms),
            "ttft_p95_ms": _delta_opt(cs.ttft_p95_ms, bs.ttft_p95_ms),
            "e2e_avg_ms": _delta_opt(cs.e2e_avg_ms, bs.e2e_avg_ms),
            "hallucination_rate": _delta_opt(cs.hallucination_rate, bs.hallucination_rate),
            "avg_tokens_per_case": _delta_opt(cs.avg_tokens_per_case, bs.avg_tokens_per_case),
            "avg_cost_usd_per_case": _delta_opt(cs.avg_cost_usd_per_case, bs.avg_cost_usd_per_case),
        }

        base_map = {c.case_id: c.passed for c in base.cases}
        cand_map = {c.case_id: c.passed for c in cand.cases}
        common_ids = sorted(set(base_map) & set(cand_map))
        newly_regressed = [cid for cid in common_ids if base_map[cid] and not cand_map[cid]]
        newly_fixed = [cid for cid in common_ids if not base_map[cid] and cand_map[cid]]

        if base.gate_passed == cand.gate_passed:
            gate_changed = "UNCHANGED_PASS" if cand.gate_passed else "UNCHANGED_FAIL"
        elif cand.gate_passed:
            gate_changed = "FAIL_TO_PASS"
        else:
            gate_changed = "PASS_TO_FAIL"

        return EvalRunDiff(
            baseline_run_id=baseline_run_id,
            candidate_run_id=candidate_run_id,
            metric_deltas=deltas,
            newly_regressed_cases=newly_regressed,
            newly_fixed_cases=newly_fixed,
            gate_changed=gate_changed,
        )
