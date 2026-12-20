"""
app/core/sandbox/contracts.py
=============================
强隔离执行沙盒的极窄对外契约（Deep Module Interface）。

调用方不可见底层后端（Docker / bwrap / Fake），也不可指定网络开关、
宿主机挂载路径或环境变量透传，默认拒绝且默认断网。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Dict, Literal, Protocol, Tuple, Union

SandboxKind = Literal["file_parse", "python_analysis"]


class SandboxUnavailableError(RuntimeError):
    """强隔离后端不可用时抛出（生产环境 Fail-Closed，严禁静默降级）。"""


class SandboxInputRejectedError(ValueError):
    """输入违反静态安全预检规则（路径穿越、命令非法、文件超限等）。"""


@dataclass(frozen=True)
class SandboxRequest:
    """沙盒执行请求；刻意不暴露 network / env / host_mount 等危险字段。"""

    kind: SandboxKind
    command: Tuple[str, ...]
    input_files: Dict[str, Union[bytes, Path]] = field(default_factory=dict)
    timeout_s: int = 30
    memory_mb: int = 512
    cpus: float = 1.0
    max_input_bytes: int = 50 * 1024 * 1024
    max_output_bytes: int = 10 * 1024 * 1024
    max_log_bytes: int = 256 * 1024


@dataclass(frozen=True)
class SandboxResult:
    """沙盒执行结果；所有日志与产物均已按上限截断。"""

    exit_code: int
    stdout: str
    stderr: str
    artifacts: Dict[str, bytes] = field(default_factory=dict)
    timed_out: bool = False
    oom_killed: bool = False
    duration_ms: float = 0.0
    backend: str = ""


class SandboxExecutor(Protocol):
    """统一强隔离执行接缝。"""

    async def run(self, request: SandboxRequest) -> SandboxResult: ...
