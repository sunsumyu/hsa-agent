"""
domains/legal/documents/sandbox_upload_bridge.py
================================================
法律文书二进制上传解析与 SandboxExecutor 的统一桥接层。

安全契约：
1. 对 `.pdf` / `.docx` / `.zip` 始终先执行体积、魔数与反 Zip Bomb 静态预检；
2. 当全局已装配强隔离沙盒（`is_sandbox_configured()`）或显式开启强制模式
   （`ARGUS_SANDBOX_REQUIRE_FILE_PARSE=true`）时，必须经
   `parse_untrusted_file_in_sandbox` 在隔离容器内解析，严禁静默降级至宿主机解析；
3. 未配置沙盒且未开启强制模式时（本地离线开发/无 Docker 单元测试），
   在通过静态预检后回落至现有 `extract_document_with_metadata` 保持兼容。
"""

from __future__ import annotations

from typing import Any, Dict, Tuple

from app.core.documents.sandbox_file_parser import (
    parse_untrusted_file_in_sandbox,
    validate_untrusted_upload,
)
from app.core.sandbox import (
    is_sandbox_configured,
    is_sandbox_file_parse_required,
)
from domains.legal.documents.document_parser import extract_document_with_metadata

_SANDBOX_GUARDED_EXTENSIONS = frozenset({".pdf", ".docx", ".zip"})


class SandboxParseExecutionError(RuntimeError):
    """沙盒文件解析执行失败（超时、OOM 或非零退出码），拒绝静默降级。"""


async def extract_uploaded_document_safe(
    filename: str,
    data: bytes,
    *,
    timeout_s: int = 30,
) -> Tuple[str, int, Dict[str, Any]]:
    """安全提取上传文件文本与元数据；沙盒启用或强制时严禁降级到宿主机解析。"""
    ext = "." + filename.rsplit(".", 1)[-1].lower() if "." in (filename or "") else ""
    if ext in _SANDBOX_GUARDED_EXTENSIONS:
        safe_probe_name = f"upload{ext}"
        validate_untrusted_upload(safe_probe_name, data)

        if is_sandbox_configured() or is_sandbox_file_parse_required():
            parsed = await parse_untrusted_file_in_sandbox(
                safe_probe_name,
                data,
                timeout_s=timeout_s,
            )
            if parsed.timed_out:
                raise SandboxParseExecutionError("沙盒解析超时，已终止处理")
            if parsed.oom_killed:
                raise SandboxParseExecutionError("沙盒解析超出内存上限，已终止处理")
            if parsed.exit_code != 0:
                raise SandboxParseExecutionError(
                    f"沙盒解析失败（exit_code={parsed.exit_code}），拒绝降级至宿主机解析"
                )
            text = (parsed.content or "").strip()
            return (
                text,
                1,
                {
                    "ocr_used": False,
                    "ocr_confidence": None,
                    "ocr_warning": None,
                    "sandbox_backend": parsed.backend,
                },
            )

    return extract_document_with_metadata(filename, data)
