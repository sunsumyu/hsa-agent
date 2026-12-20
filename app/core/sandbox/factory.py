"""
app/core/sandbox/factory.py
===========================
Fail-Closed 沙盒执行器工厂。

原则：未显式配置或未检测到强隔离后端时直接抛 SandboxUnavailableError，
严禁静默降级为宿主机裸 subprocess.run。
"""

from __future__ import annotations

from typing import Optional

from app.core.sandbox.contracts import SandboxExecutor, SandboxUnavailableError
from app.core.sandbox.fake_adapter import FakeSandboxAdapter

_CONFIGURED_EXECUTOR: Optional[SandboxExecutor] = None


def configure_sandbox_executor(executor: Optional[SandboxExecutor]) -> None:
    """注入全局沙盒执行器（测试或启动装配用；传 None 可恢复默认未配置态）。"""
    global _CONFIGURED_EXECUTOR
    _CONFIGURED_EXECUTOR = executor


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
