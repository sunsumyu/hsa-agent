"""
app/core/sandbox/sandbox_tool.py
================================
面向 Agent 的受控 Python 数据分析工具（@tool）。

安全边界：
- 仅暴露 script_code 与可选 snapshot_csv（UTF-8 文本），绝不暴露网络开关、
  宿主机路径、环境变量或数据库连接参数；
- 内部统一调用 run_python_analysis_in_sandbox()，未配置强隔离后端时 Fail-Closed；
- 返回受控 JSON 摘要，便于上层确定性核验与 EgressGate 放行。
"""

from __future__ import annotations

import json
from typing import Optional

from langchain_core.tools import tool

from app.core.sandbox.contracts import SandboxInputRejectedError, SandboxUnavailableError
from app.core.sandbox.python_analysis import run_python_analysis_in_sandbox


@tool
async def run_sandboxed_python_analysis(
    script_code: str,
    snapshot_csv: Optional[str] = None,
    timeout_s: int = 30,
) -> str:
    """在断网、只读、无密钥的强隔离沙盒中运行受控 Python 统计分析脚本。

    数据快照会以只读方式挂载在 `/in/snapshot.csv`，脚本可将汇总指标写入
    `/out/metrics.json`。本工具不可访问数据库、宿主机文件或外网。
    """
    snapshot_bytes = snapshot_csv.encode("utf-8") if snapshot_csv is not None else None
    try:
        res = await run_python_analysis_in_sandbox(
            script_code,
            snapshot_name="snapshot.csv",
            snapshot_bytes=snapshot_bytes,
            timeout_s=timeout_s,
        )
    except (SandboxUnavailableError, SandboxInputRejectedError) as exc:
        return json.dumps(
            {"ok": False, "error": str(exc), "error_type": type(exc).__name__},
            ensure_ascii=False,
        )

    return json.dumps(
        {
            "ok": res.exit_code == 0 and not res.timed_out and not res.oom_killed,
            "exit_code": res.exit_code,
            "timed_out": res.timed_out,
            "oom_killed": res.oom_killed,
            "backend": res.backend,
            "metrics": res.metrics,
            "stdout": res.stdout,
            "stderr": res.stderr,
        },
        ensure_ascii=False,
    )
