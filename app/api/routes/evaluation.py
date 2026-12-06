"""
app/api/routes/evaluation.py
============================
Thin FastAPI controller exposing the 5-dimensional Evaluation Workbench API:
datasets, run execution/jobs, history CRUD, Before/After comparison,
Markdown/JSON export, runtime telemetry, and legacy baseline import.
"""

from __future__ import annotations

import asyncio
import os
import uuid
from typing import Any, Dict, Literal, Optional

from fastapi import APIRouter, Query
from fastapi.responses import PlainTextResponse
from pydantic import BaseModel, Field

from app.api.envelope import ResponseEnvelope
from app.core.evaluation.models import EvalGateThresholds
from app.core.evaluation.runner import EvaluationSuiteRunner
from app.core.evaluation.store import EvalHistoryStore
from app.core.evaluation.telemetry import runtime_telemetry_ring

router = APIRouter(prefix="/api/eval", tags=["Evaluation Workbench"])

_JOBS: Dict[str, Dict[str, Any]] = {}
_BACKGROUND_TASKS: set[asyncio.Task[Any]] = set()


def _get_runner() -> EvaluationSuiteRunner:
    return EvaluationSuiteRunner(store=EvalHistoryStore())


def _resolve_safe_dataset_target(dataset_path: str, mode: str) -> str:
    if mode == "legal" or dataset_path == "legal_benchmark":
        return "legal_benchmark"
    allowed_paths = {item["path"] for item in _get_runner().list_available_datasets()}
    normalized = dataset_path.replace("\\", "/").strip()
    if normalized in allowed_paths:
        return normalized
    abs_target = os.path.abspath(normalized)
    eval_root = os.path.abspath("tests/eval")
    if abs_target.startswith(eval_root + os.sep) and os.path.isfile(abs_target):
        return normalized
    raise ValueError(f"不支持或越权的评测数据集路径: {dataset_path}")


class CreateEvalRunRequest(BaseModel):
    """Request payload for triggering a 5-dimensional evaluation run."""

    dataset_path: str = "tests/eval/golden_dataset.json"
    mode: Literal["local", "legal", "live"] = "local"
    thresholds: EvalGateThresholds = Field(default_factory=EvalGateThresholds)
    limit: Optional[int] = Field(default=None, ge=1, le=200)
    async_run: bool = False


@router.get("/datasets")
async def list_eval_datasets():
    """List available golden evaluation datasets and built-in benchmark suites."""
    datasets = _get_runner().list_available_datasets()
    return ResponseEnvelope.success(data={"datasets": datasets})


@router.get("/runs")
async def list_eval_runs(
    limit: int = Query(default=30, ge=1, le=200),
    suite_name: Optional[str] = Query(default=None),
):
    """List persisted evaluation runs ordered newest first."""
    runs = _get_runner().store.list_runs(limit=limit, suite_name=suite_name)
    return ResponseEnvelope.success(data={"runs": [r.model_dump() for r in runs]})


@router.get("/runs/{run_id}")
async def get_eval_run(run_id: str):
    """Fetch full 5-dimensional evaluation report and per-case details."""
    report = _get_runner().store.get_run(run_id)
    if report is None:
        raise KeyError(f"评测记录不存在: {run_id}")
    return ResponseEnvelope.success(data=report.model_dump())


@router.delete("/runs/{run_id}")
async def delete_eval_run(run_id: str):
    """Delete an evaluation run by ID."""
    deleted = _get_runner().store.delete_run(run_id)
    if not deleted:
        raise KeyError(f"评测记录不存在: {run_id}")
    return ResponseEnvelope.success(message=f"已删除评测记录 {run_id}")


@router.get("/runs/{run_id}/export")
async def export_eval_run(
    run_id: str,
    format: Literal["markdown", "json"] = Query(default="markdown"),
):
    """Export an evaluation report as Markdown scorecard or JSON."""
    report = _get_runner().store.get_run(run_id)
    if report is None:
        raise KeyError(f"评测记录不存在: {run_id}")
    if format == "json":
        return ResponseEnvelope.success(data=report.model_dump())
    md_text = EvaluationSuiteRunner.export_markdown_report(report)
    return PlainTextResponse(content=md_text, media_type="text/markdown; charset=utf-8")


async def _run_eval_job(
    job_id: str,
    target: str,
    req: CreateEvalRunRequest,
) -> None:
    runner = _get_runner()

    def _on_progress(done: int, total: int) -> None:
        _JOBS[job_id]["completed_cases"] = done
        _JOBS[job_id]["total_cases"] = total

    try:
        report = await runner.arun_suite(
            target,
            mode=req.mode,
            thresholds=req.thresholds,
            limit=req.limit,
            save=True,
            progress_cb=_on_progress,
        )
        _JOBS[job_id].update(
            {
                "status": "completed",
                "run_id": report.run_id,
                "gate_passed": report.gate_passed,
            }
        )
    except Exception as exc:
        _JOBS[job_id].update({"status": "failed", "error": str(exc)})


@router.post("/runs")
async def create_eval_run(req: CreateEvalRunRequest):
    """Run a 5-dimensional evaluation suite synchronously or as a background job."""
    target = _resolve_safe_dataset_target(req.dataset_path, req.mode)
    if not req.async_run:
        report = await _get_runner().arun_suite(
            target,
            mode=req.mode,
            thresholds=req.thresholds,
            limit=req.limit,
            save=True,
        )
        return ResponseEnvelope.success(data=report.model_dump(), message="评测完成")

    job_id = f"job_{uuid.uuid4().hex[:10]}"
    _JOBS[job_id] = {
        "job_id": job_id,
        "status": "running",
        "completed_cases": 0,
        "total_cases": 0,
        "run_id": None,
        "error": None,
    }
    task = asyncio.create_task(_run_eval_job(job_id, target, req))
    _BACKGROUND_TASKS.add(task)
    task.add_done_callback(_BACKGROUND_TASKS.discard)
    return ResponseEnvelope.success(data=_JOBS[job_id], message="评测任务已提交")


@router.get("/jobs/{job_id}")
async def get_eval_job(job_id: str):
    """Poll asynchronous evaluation job progress."""
    job = _JOBS.get(job_id)
    if job is None:
        raise KeyError(f"评测任务不存在: {job_id}")
    return ResponseEnvelope.success(data=job)


@router.get("/compare")
async def compare_eval_runs(
    baseline: str = Query(..., min_length=1),
    candidate: str = Query(..., min_length=1),
):
    """Compare two evaluation runs across all 5 dimensions and case regressions."""
    diff = _get_runner().store.compare_runs(baseline, candidate)
    return ResponseEnvelope.success(data=diff.model_dump())


@router.get("/runtime-telemetry")
async def get_runtime_telemetry():
    """Return live streaming TTFT P50/P95, tool success rate, and request cost snapshot."""
    return ResponseEnvelope.success(data=runtime_telemetry_ring.get_snapshot())


@router.post("/import-baseline")
async def import_legacy_baseline():
    """Idempotently import scratch/v6_benchmark_result.json without modifying source file."""
    report = _get_runner().import_legacy_v6_baseline()
    if report is None:
        raise KeyError("未找到 V6 实跑基线文件 scratch/v6_benchmark_result.json")
    return ResponseEnvelope.success(data=report.model_dump(), message="V6 基线已只读导入")
