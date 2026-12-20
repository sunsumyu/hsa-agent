"""
app/core/sandbox/input_guard.py
===============================
沙盒输入输出安全预检与截断工具（深模块内部实现）。

负责：
1. 校验 SandboxRequest 基础数值边界与命令非空；
2. 校验 input_files 文件名为扁平安全相对名，防止路径穿越；
3. 按上限校验输入总大小；
4. 提供固定环境变量白名单（绝不透传宿主 os.environ）；
5. 安全截断 stdout/stderr 字节数；
6. 安全收集 /out 产物：严禁跟随符号链接、严禁超限。
"""

from __future__ import annotations

import os
import re
import stat
from pathlib import Path
from typing import Dict, Mapping, Optional, Tuple

from app.core.sandbox.contracts import SandboxInputRejectedError, SandboxRequest

_SAFE_FILENAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")
_VALID_KINDS = frozenset({"file_parse", "python_analysis"})

# 固定最小环境变量白名单：绝不继承宿主 os.environ，防止泄漏 API Key / DB 密码 / 管理令牌。
BASE_SANDBOX_ENV: Mapping[str, str] = {
    "HOME": "/tmp",
    "TMPDIR": "/tmp",
    "PYTHONNOUSERSITE": "1",
    "PYTHONDONTWRITEBYTECODE": "1",
    "PYTHONUNBUFFERED": "1",
    "MPLCONFIGDIR": "/tmp/mpl",
    "LC_ALL": "C.UTF-8",
    "LANG": "C.UTF-8",
}


def build_sandbox_env() -> Dict[str, str]:
    """返回隔离环境变量白名单副本（完全忽略宿主机环境变量）。"""
    return dict(BASE_SANDBOX_ENV)


def validate_safe_filename(name: str) -> str:
    """只允许扁平相对文件名，拒绝空名、分隔符、..、驱动器前缀与异常字符。"""
    if not isinstance(name, str) or not name:
        raise SandboxInputRejectedError("input filename must be a non-empty string")
    if "/" in name or "\\" in name or ".." in name or ":" in name or "\x00" in name:
        raise SandboxInputRejectedError(f"unsafe sandbox filename rejected: {name!r}")
    if not _SAFE_FILENAME_RE.fullmatch(name):
        raise SandboxInputRejectedError(f"invalid sandbox filename format: {name!r}")
    return name


def validate_request(request: SandboxRequest) -> None:
    """对沙盒请求执行静态硬边界校验。"""
    if request.kind not in _VALID_KINDS:
        raise SandboxInputRejectedError(f"unsupported sandbox kind: {request.kind!r}")
    if not request.command or any(not isinstance(arg, str) or not arg or "\x00" in arg for arg in request.command):
        raise SandboxInputRejectedError("sandbox command must be a non-empty tuple of safe strings")
    if request.timeout_s <= 0 or request.timeout_s > 600:
        raise SandboxInputRejectedError(f"timeout_s out of allowed range (1..600): {request.timeout_s}")
    if request.memory_mb < 64 or request.memory_mb > 8192:
        raise SandboxInputRejectedError(f"memory_mb out of allowed range (64..8192): {request.memory_mb}")
    if request.cpus <= 0 or request.cpus > 8:
        raise SandboxInputRejectedError(f"cpus out of allowed range (0..8]: {request.cpus}")
    if request.max_input_bytes <= 0 or request.max_output_bytes <= 0 or request.max_log_bytes <= 0:
        raise SandboxInputRejectedError("byte limits must be positive integers")

    total_bytes = 0
    for filename, payload in request.input_files.items():
        validate_safe_filename(filename)
        if isinstance(payload, bytes):
            total_bytes += len(payload)
        elif isinstance(payload, Path):
            if not payload.is_file() or payload.is_symlink():
                raise SandboxInputRejectedError(f"input file path must be a regular file: {filename!r}")
            total_bytes += payload.stat().st_size
        else:
            raise SandboxInputRejectedError(f"unsupported input payload type for {filename!r}")
        if total_bytes > request.max_input_bytes:
            raise SandboxInputRejectedError(
                f"total input size exceeds max_input_bytes ({request.max_input_bytes})"
            )


def truncate_text_bytes(text: str, max_bytes: int) -> Tuple[str, bool]:
    """按 UTF-8 字节上限安全截断文本，返回 (文本, 是否被截断)。"""
    raw = (text or "").encode("utf-8", errors="replace")
    if len(raw) <= max_bytes:
        return text or "", False
    clipped = raw[:max_bytes].decode("utf-8", errors="ignore")
    return clipped, True


def collect_safe_artifacts(
    out_dir: Path,
    max_output_bytes: int,
    allowed_extensions: Optional[frozenset[str]] = None,
) -> Dict[str, bytes]:
    """从隔离输出目录安全收集产物：严禁跟随符号链接、严禁越界、严禁超总字节上限。"""
    if not out_dir.exists() or not out_dir.is_dir():
        return {}

    artifacts: Dict[str, bytes] = {}
    total = 0
    root_resolved = out_dir.resolve()

    for entry in sorted(out_dir.iterdir(), key=lambda p: p.name):
        # 严禁跟随符号链接（兼容 Windows 上 Linux 容器创建的 reparse point / symlink）
        try:
            st = os.lstat(entry)
        except OSError:
            continue
        if stat.S_ISLNK(st.st_mode) or not stat.S_ISREG(st.st_mode):
            continue
        try:
            validate_safe_filename(entry.name)
            resolved = entry.resolve()
            resolved.relative_to(root_resolved)
        except (SandboxInputRejectedError, ValueError, OSError):
            continue
        if allowed_extensions is not None and entry.suffix.lower() not in allowed_extensions:
            continue

        # 避免读取异常膨胀文件
        size = st.st_size
        if size < 0 or total + size > max_output_bytes:
            continue
        try:
            data = entry.read_bytes()
        except OSError:
            continue
        if total + len(data) > max_output_bytes:
            continue
        artifacts[entry.name] = data
        total += len(data)

    return artifacts
