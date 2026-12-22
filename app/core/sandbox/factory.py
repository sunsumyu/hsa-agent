"""
app/core/sandbox/factory.py
===========================
Fail-Closed 沙盒执行器工厂。

原则：未显式配置或未检测到强隔离后端时直接抛 SandboxUnavailableError，
严禁静默降级为宿主机裸 subprocess.run。
"""

from __future__ import annotations

import os
from typing import Optional

from app.core.sandbox.contracts import SandboxExecutor, SandboxUnavailableError
from app.core.sandbox.fake_adapter import FakeSandboxAdapter

_CONFIGURED_EXECUTOR: Optional[SandboxExecutor] = None


def configure_sandbox_executor(executor: Optional[SandboxExecutor]) -> None:
    """注入全局沙盒执行器（测试或启动装配用；传 None 可恢复默认未配置态）。"""
    global _CONFIGURED_EXECUTOR
    _CONFIGURED_EXECUTOR = executor


def is_sandbox_configured() -> bool:
    """返回是否已显式装配强隔离沙盒执行器（不含 allow_fake 临时兜底）。"""
    return _CONFIGURED_EXECUTOR is not None


def is_sandbox_file_parse_required() -> bool:
    """是否强制要求不可信二进制文件解析走强隔离沙盒（Fail-Closed）。"""
    flag = (os.getenv("ARGUS_SANDBOX_REQUIRE_FILE_PARSE") or "").strip().lower()
    return flag in ("1", "true", "yes", "on")


def configure_sandbox_from_env() -> Optional[str]:
    """按环境变量 ARGUS_SANDBOX_BACKEND 装配沙盒后端（默认空/disabled 保持 Fail-Closed）。

    - "" / "disabled" / "none": 不装配，调用 get_sandbox_executor() 时直接抛 SandboxUnavailableError；
    - "docker": 装配 DockerSandboxAdapter；
    - 其它未知值: 直接抛 SandboxUnavailableError（拒绝静默忽略或降级）。
    """
    backend = (os.getenv("ARGUS_SANDBOX_BACKEND") or "").strip().lower()
    if backend in ("", "disabled", "none"):
        configure_sandbox_executor(None)
        return None
    if backend == "docker":
        from app.core.sandbox.docker_adapter import DockerSandboxAdapter

        configure_sandbox_executor(DockerSandboxAdapter())
        return "docker"
    raise SandboxUnavailableError(
        f"Unsupported ARGUS_SANDBOX_BACKEND={backend!r}. Expected 'docker' or 'disabled'."
    )


def get_sandbox_executor(*, allow_fake: bool = False) -> SandboxExecutor:
    """获取当前可用的沙盒执行器。

    - 若已通过 configure_sandbox_executor 显式注入，则直接返回；
    - 否则仅在 allow_fake=True（显式单测/离线模式）时返回 FakeSandboxAdapter；
    - 默认抛出 SandboxUnavailableError（Fail-Closed，绝不降级裸执行）。
    """
    if _CONFIGURED_EXECUTOR is not None:
        return _CONFIGURED_EXECUTOR
    if allow_fake:
        return FakeSandboxAdapter()
    raise SandboxUnavailableError(
        "No strong sandbox backend is configured (expected DockerSandboxAdapter in Phase 2). "
        "Refusing to fall back to unsandboxed host execution."
    )
