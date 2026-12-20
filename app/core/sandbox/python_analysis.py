"""
app/core/sandbox/python_analysis.py
===================================
Python 复杂分析（Code Interpreter）的受控沙盒入口（第二个真实 SandboxExecutor 接入点）。

设计铁律：
1. 不直连 ClickHouse / Neo4j / 任何外部数据库——仅接收主流程经 SQLGuardian 导出后的只读快照 bytes；
2. 脚本与快照统一以只读方式挂载至容器 /in；
3. 统一经 SandboxExecutor.run(kind="python_analysis") 执行（固定断网、只读根、环境变量白名单）；
4. 仅返回 stdout/stderr、白名单产物与解析后的 metrics.json（若有），供上层确定性对账。
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from typing import Any, Dict, Optional

from app.core.sandbox.contracts import (
    SandboxExecutor,
    SandboxInputRejectedError,
    SandboxRequest,
    SandboxResult,
)
from app.core.sandbox.factory import get_sandbox_executor
from app.core.sandbox.input_guard import validate_safe_filename

DEFAULT_MAX_SCRIPT_BYTES = 128 * 1024
_ALLOWED_SNAPSHOT_EXTS = frozenset({".csv", ".json", ".parquet", ".tsv"})


@dataclass(frozen=True)
class PythonAnalysisResult:
    """受控 Python 分析执行结果。"""

    exit_code: int
    stdout: str
    stderr: str
    metrics: Optional[Dict[str, Any]] = None
    artifacts: Dict[str, bytes] = field(default_factory=dict)
    timed_out: bool = False
    oom_killed: bool = False
    backend: str = ""


async def run_python_analysis_in_sandbox(
    script_code: str,
    *,
    snapshot_name: str = "snapshot.csv",
    snapshot_bytes: Optional[bytes] = None,
    executor: Optional[SandboxExecutor] = None,
    timeout_s: int = 30,
    memory_mb: int = 512,
    cpus: float = 1.0,
) -> PythonAnalysisResult:
    """在强隔离沙盒中执行受控 Python 数据分析脚本，绝不透传数据库凭证或宿主环境。"""
    if not isinstance(script_code, str) or not script_code.strip():
        raise SandboxInputRejectedError("analysis script_code must be a non-empty string")
    script_bytes = script_code.encode("utf-8")
    if len(script_bytes) > DEFAULT_MAX_SCRIPT_BYTES:
        raise SandboxInputRejectedError(
            f"analysis script size {len(script_bytes)} exceeds limit {DEFAULT_MAX_SCRIPT_BYTES}"
        )

    input_files: Dict[str, bytes] = {"analysis.py": script_bytes}
    if snapshot_bytes is not None:
        safe_snapshot = validate_safe_filename(snapshot_name)
        suffix = "." + safe_snapshot.rsplit(".", 1)[-1].lower() if "." in safe_snapshot else ""
        if suffix not in _ALLOWED_SNAPSHOT_EXTS:
            raise SandboxInputRejectedError(f"unsupported snapshot extension: {suffix!r}")
        input_files[safe_snapshot] = snapshot_bytes

    sbx = executor if executor is not None else get_sandbox_executor()
    req = SandboxRequest(
        kind="python_analysis",
        command=("python", "/in/analysis.py"),
        input_files=input_files,
        timeout_s=timeout_s,
        memory_mb=memory_mb,
        cpus=cpus,
    )
    result: SandboxResult = await sbx.run(req)

    metrics: Optional[Dict[str, Any]] = None
    raw_metrics = result.artifacts.get("metrics.json")
    if raw_metrics:
        try:
            parsed = json.loads(raw_metrics.decode("utf-8", errors="replace"))
            if isinstance(parsed, dict):
                metrics = parsed
        except json.JSONDecodeError:
            metrics = None

    return PythonAnalysisResult(
        exit_code=result.exit_code,
        stdout=result.stdout,
        stderr=result.stderr,
        metrics=metrics,
        artifacts=result.artifacts,
        timed_out=result.timed_out,
        oom_killed=result.oom_killed,
        backend=result.backend,
    )
