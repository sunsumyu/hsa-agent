"""
app/core/sandbox/docker_adapter.py
==================================
生产级 Docker 强隔离沙盒适配器（Phase 2）。

设计原则：
- 固定 --network=none、--read-only、--cap-drop=ALL、--security-opt=no-new-privileges、
  --user=65534:65534、--pids-limit=64、内存/CPU 硬限制与只读 /in 挂载；
- 仅通过白名单注入环境变量，绝不透传宿主 os.environ；
- 超时后显式执行 docker kill <name> 清理孤儿容器；
- 找不到 docker 或 daemon 不可达时抛 SandboxUnavailableError（Fail-Closed）；
- 审计留痕失败记 warning 告警，不静默吞掉。
"""

from __future__ import annotations

import asyncio
import hashlib
import shutil
import subprocess
import tempfile
import time
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Awaitable, Callable, Dict, FrozenSet, List, Mapping, Optional, Tuple

from loguru import logger

from app.core.sandbox.contracts import (
    SandboxKind,
    SandboxRequest,
    SandboxResult,
    SandboxUnavailableError,
)
from app.core.sandbox.input_guard import (
    build_sandbox_env,
    collect_safe_artifacts,
    truncate_text_bytes,
    validate_request,
)

DEFAULT_KIND_IMAGES: Mapping[SandboxKind, str] = {
    "file_parse": "argus-sandbox-parser:latest",
    "python_analysis": "argus-sandbox-pyanalysis:latest",
}

DEFAULT_ALLOWED_EXTENSIONS: Mapping[SandboxKind, FrozenSet[str]] = {
    "file_parse": frozenset({".txt", ".md", ".json"}),
    "python_analysis": frozenset({".json", ".csv", ".png", ".txt"}),
}

CommandRunner = Callable[[List[str], int], Awaitable[Tuple[int, bytes, bytes, bool]]]


@dataclass(frozen=True)
class DockerSandboxConfig:
    """Docker 适配器配置（集中管理镜像与权限边界）。"""

    docker_bin: str = "docker"
    images: Mapping[SandboxKind, str] = None  # type: ignore[assignment]
    allowed_extensions: Mapping[SandboxKind, FrozenSet[str]] = None  # type: ignore[assignment]
    pids_limit: int = 64
    tmpfs_size_mb: int = 128

    def __post_init__(self) -> None:
        if self.images is None:
            object.__setattr__(self, "images", dict(DEFAULT_KIND_IMAGES))
        if self.allowed_extensions is None:
            object.__setattr__(self, "allowed_extensions", dict(DEFAULT_ALLOWED_EXTENSIONS))


def _compute_input_hash(request: SandboxRequest) -> str:
    h = hashlib.sha256()
    h.update(request.kind.encode("utf-8"))
    for arg in request.command:
        h.update(b"\x00")
        h.update(arg.encode("utf-8", errors="replace"))
    for name in sorted(request.input_files.keys()):
        payload = request.input_files[name]
        h.update(b"\x00")
        h.update(name.encode("utf-8"))
        if isinstance(payload, bytes):
            h.update(payload)
        else:
            h.update(str(payload.stat().st_size).encode("ascii"))
    return h.hexdigest()


def _safe_record_sandbox_exec(
    *,
    request: SandboxRequest,
    result: SandboxResult,
    input_hash: str,
) -> None:
    """记录沙盒执行审计事件；写入失败时发 warning 告警而不吞成 debug。"""
    try:
        from app.core.governance.policy_engine import get_governance_policy

        if not get_governance_policy().audit.enabled:
            return
        from app.core.context.context import principal_context
        from app.core.governance.audit_trail import get_audit_trail

        principal = principal_context.get()
        outcome = "timeout" if result.timed_out else ("oom" if result.oom_killed else ("ok" if result.exit_code == 0 else "error"))
        get_audit_trail().record(
            event_type="sandbox_exec",
            principal_id=getattr(principal, "user_id", "anonymous") if principal else "anonymous",
            role=getattr(principal, "role", "junior") if principal else "junior",
            tenant_id=getattr(principal, "tenant_id", None) if principal else None,
            action=f"sandbox:{request.kind}",
            outcome=outcome,
            input_summary=f"kind={request.kind} files={len(request.input_files)} hash={input_hash[:12]}",
            params_sanitized={
                "kind": request.kind,
                "input_hash": input_hash,
                "timeout_s": request.timeout_s,
                "memory_mb": request.memory_mb,
                "file_count": len(request.input_files),
            },
            result_pointer={
                "exit_code": result.exit_code,
                "timed_out": result.timed_out,
                "oom_killed": result.oom_killed,
                "artifact_count": len(result.artifacts),
                "duration_ms": round(result.duration_ms, 2),
                "backend": result.backend,
            },
        )
    except Exception as exc:
        logger.warning("[Sandbox] 审计日志写入失败 (input_hash={}): {}", input_hash[:12], exc)


def build_docker_command(
    *,
    config: DockerSandboxConfig,
    request: SandboxRequest,
    container_name: str,
    in_dir: Path,
    out_dir: Path,
    env: Optional[Mapping[str, str]] = None,
) -> List[str]:
    """构建加固后的 docker run 命令行（纯函数，便于单测直接断言安全参数）。"""
    image = config.images.get(request.kind)
    if not image:
        raise SandboxUnavailableError(f"No sandbox image configured for kind={request.kind!r}")

    mem_spec = f"{request.memory_mb}m"
    cmd: List[str] = [
        config.docker_bin,
        "run",
        "--rm",
        "--name",
        container_name,
        "--network=none",
        "--read-only",
        "--cap-drop=ALL",
        "--security-opt=no-new-privileges",
        "--user=65534:65534",
        f"--pids-limit={config.pids_limit}",
        f"--memory={mem_spec}",
        f"--memory-swap={mem_spec}",
        f"--cpus={request.cpus}",
        f"--tmpfs=/tmp:rw,noexec,nosuid,size={config.tmpfs_size_mb}m",
        "-v",
        f"{in_dir.resolve()}:/in:ro",
        "-v",
        f"{out_dir.resolve()}:/out:rw",
    ]
    sandbox_env = env if env is not None else build_sandbox_env()
    for key, value in sorted(sandbox_env.items()):
        cmd.extend(["-e", f"{key}={value}"])
    cmd.append(image)
    cmd.extend(request.command)
    return cmd


def _run_docker_blocking(
    cmd: List[str],
    timeout_s: int,
    container_name: str,
    docker_bin: str,
) -> Tuple[int, bytes, bytes, bool]:
    """同步执行 docker run（兼容 Windows SelectorEventLoop，避免 create_subprocess_exec 抛 NotImplementedError）。"""
    try:
        completed = subprocess.run(
            cmd,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            timeout=timeout_s,
            check=False,
        )
        return int(completed.returncode), completed.stdout, completed.stderr, False
    except subprocess.TimeoutExpired:
        try:
            subprocess.run(
                [docker_bin, "kill", container_name],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=5,
                check=False,
            )
        except Exception as exc:
            logger.warning("[Sandbox] 超时清理容器 {} 失败: {}", container_name, exc)
        return -1, b"", b"sandbox execution timed out", True


async def _default_command_runner(
    cmd: List[str],
    timeout_s: int,
    container_name: str,
    docker_bin: str,
) -> Tuple[int, bytes, bytes, bool]:
    """默认异步命令执行器；通过线程池运行同步子进程以兼容 Windows SelectorEventLoop。"""
    return await asyncio.to_thread(_run_docker_blocking, cmd, timeout_s, container_name, docker_bin)


class DockerSandboxAdapter:
    """基于 Docker 容器硬隔离的 SandboxExecutor 实现。"""

    def __init__(
        self,
        config: Optional[DockerSandboxConfig] = None,
        *,
        runner: Optional[CommandRunner] = None,
        skip_binary_check: bool = False,
    ) -> None:
        self._config = config or DockerSandboxConfig()
        self._runner = runner
        self._skip_binary_check = skip_binary_check

    def _ensure_docker_available(self) -> None:
        if self._skip_binary_check or self._runner is not None:
            return
        if shutil.which(self._config.docker_bin) is None:
            raise SandboxUnavailableError(
                f"Docker binary {self._config.docker_bin!r} not found. "
                "Refusing to fall back to unsandboxed execution."
            )

    def _materialize_inputs(self, request: SandboxRequest, in_dir: Path) -> None:
        for filename, payload in request.input_files.items():
            target = in_dir / filename
            if isinstance(payload, bytes):
                target.write_bytes(payload)
            else:
                shutil.copyfile(payload, target)

    async def run(self, request: SandboxRequest) -> SandboxResult:
        validate_request(request)
        self._ensure_docker_available()

        container_name = f"argus-sbx-{request.kind}-{uuid.uuid4().hex[:12]}"
        input_hash = _compute_input_hash(request)
        start = time.perf_counter()

        work_root = Path(tempfile.mkdtemp(prefix="argus_sbx_"))
        in_dir = work_root / "in"
        out_dir = work_root / "out"
        in_dir.mkdir(parents=True, exist_ok=True)
        out_dir.mkdir(parents=True, exist_ok=True)

        try:
            self._materialize_inputs(request, in_dir)
            cmd = build_docker_command(
                config=self._config,
                request=request,
                container_name=container_name,
                in_dir=in_dir,
                out_dir=out_dir,
            )

            if self._runner is not None:
                exit_code, stdout_raw, stderr_raw, timed_out = await self._runner(cmd, request.timeout_s)
            else:
                exit_code, stdout_raw, stderr_raw, timed_out = await _default_command_runner(
                    cmd, request.timeout_s, container_name, self._config.docker_bin
                )

            stdout, _ = truncate_text_bytes(stdout_raw.decode("utf-8", errors="replace"), request.max_log_bytes)
            stderr, _ = truncate_text_bytes(stderr_raw.decode("utf-8", errors="replace"), request.max_log_bytes)
            allowed_ext = self._config.allowed_extensions.get(request.kind)
            artifacts = collect_safe_artifacts(out_dir, request.max_output_bytes, allowed_extensions=allowed_ext)
            oom_killed = (not timed_out) and exit_code == 137

            result = SandboxResult(
                exit_code=exit_code,
                stdout=stdout,
                stderr=stderr,
                artifacts=artifacts,
                timed_out=timed_out,
                oom_killed=oom_killed,
                duration_ms=(time.perf_counter() - start) * 1000.0,
                backend="docker",
            )
            _safe_record_sandbox_exec(request=request, result=result, input_hash=input_hash)
            return result
        finally:
            shutil.rmtree(work_root, ignore_errors=True)
