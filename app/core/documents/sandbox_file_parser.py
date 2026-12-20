"""
app/core/documents/sandbox_file_parser.py
=========================================
不可信上传文件（PDF / DOCX / ZIP）的沙盒解析入口（第一个真实 SandboxExecutor 接入点）。

防线层次：
1. 静态预检（进容器前）：扁平安全文件名、单文件大小上限、文件魔数校验（不信后缀名）；
2. 反 Zip Bomb（针对 .zip / .docx）：校验条目数、解压总字节数与膨胀比上限；
3. 强隔离执行：统一经 SandboxExecutor.run(kind="file_parse") 投递至断网/只读沙盒；
4. 受控返回：仅返回白名单文本/JSON 产物与执行元信息，不暴露宿主机路径。
"""

from __future__ import annotations

import io
import zipfile
from dataclasses import dataclass
from typing import Optional

from app.core.sandbox import (
    SandboxExecutor,
    SandboxInputRejectedError,
    SandboxRequest,
    SandboxResult,
    get_sandbox_executor,
    validate_safe_filename,
)

DEFAULT_MAX_FILE_BYTES = 20 * 1024 * 1024
DEFAULT_MAX_ARCHIVE_ENTRIES = 200
DEFAULT_MAX_UNCOMPRESSED_BYTES = 100 * 1024 * 1024
DEFAULT_MAX_COMPRESSION_RATIO = 50.0

_SUPPORTED_MAGIC = {
    ".pdf": (b"%PDF-",),
    ".docx": (b"PK\x03\x04", b"PK\x05\x06", b"PK\x07\x08"),
    ".zip": (b"PK\x03\x04", b"PK\x05\x06", b"PK\x07\x08"),
}


@dataclass(frozen=True)
class SandboxParsedFile:
    """沙盒文件解析后的受控结果。"""

    filename: str
    content: str
    exit_code: int
    timed_out: bool
    oom_killed: bool
    backend: str


def _inspect_zip_bomb(
    data: bytes,
    *,
    max_entries: int,
    max_uncompressed_bytes: int,
    max_ratio: float,
) -> None:
    """静态检查 ZIP / DOCX 头部元数据，防止高膨胀比或超多文件 Zip Bomb。"""
    try:
        zf = zipfile.ZipFile(io.BytesIO(data), "r")
    except zipfile.BadZipFile as exc:
        raise SandboxInputRejectedError(f"corrupted archive rejected: {exc}") from exc

    with zf:
        infos = zf.infolist()
        if len(infos) > max_entries:
            raise SandboxInputRejectedError(
                f"archive entry count {len(infos)} exceeds limit {max_entries}"
            )
        total_uncompressed = 0
        total_compressed = max(len(data), 1)
        for info in infos:
            # 拒绝归档内含路径穿越条目
            normalized = info.filename.replace("\\", "/")
            if normalized.startswith("/") or ".." in normalized.split("/"):
                raise SandboxInputRejectedError(f"unsafe archive entry path: {info.filename!r}")
            total_uncompressed += max(int(info.file_size), 0)
            if total_uncompressed > max_uncompressed_bytes:
                raise SandboxInputRejectedError(
                    f"archive uncompressed size exceeds limit {max_uncompressed_bytes}"
                )
        ratio = total_uncompressed / total_compressed
        if ratio > max_ratio:
            raise SandboxInputRejectedError(
                f"archive compression ratio {ratio:.1f}x exceeds limit {max_ratio:.1f}x"
            )


def validate_untrusted_upload(
    filename: str,
    data: bytes,
    *,
    max_file_bytes: int = DEFAULT_MAX_FILE_BYTES,
    max_archive_entries: int = DEFAULT_MAX_ARCHIVE_ENTRIES,
    max_uncompressed_bytes: int = DEFAULT_MAX_UNCOMPRESSED_BYTES,
    max_compression_ratio: float = DEFAULT_MAX_COMPRESSION_RATIO,
) -> str:
    """进沙盒前校验上传文件名、体积、魔数与反 Zip Bomb 元数据，返回小写后缀。"""
    safe_name = validate_safe_filename(filename)
    if not data:
        raise SandboxInputRejectedError("uploaded file is empty")
    if len(data) > max_file_bytes:
        raise SandboxInputRejectedError(
            f"uploaded file size {len(data)} exceeds limit {max_file_bytes}"
        )

    suffix = "." + safe_name.rsplit(".", 1)[-1].lower() if "." in safe_name else ""
    expected_magics = _SUPPORTED_MAGIC.get(suffix)
    if expected_magics is None:
        raise SandboxInputRejectedError(f"unsupported upload file extension: {suffix!r}")
    if not any(data.startswith(m) for m in expected_magics):
        raise SandboxInputRejectedError(f"file magic bytes do not match extension {suffix!r}")

    if suffix in (".zip", ".docx"):
        _inspect_zip_bomb(
            data,
            max_entries=max_archive_entries,
            max_uncompressed_bytes=max_uncompressed_bytes,
            max_ratio=max_compression_ratio,
        )
    return suffix


# 注入沙盒容器内执行的真实纯离线解析脚本（输出写至 /out/parsed.txt）
_PARSER_SCRIPT = r"""
import pathlib, sys, zipfile

in_path = pathlib.Path(sys.argv[1])
out_path = pathlib.Path('/out/parsed.txt')
ext = in_path.suffix.lower()

if ext == '.pdf':
    from pypdf import PdfReader
    reader = PdfReader(str(in_path))
    parts = [(page.extract_text() or '').strip() for page in reader.pages]
    text = '\n\n'.join(p for p in parts if p)
elif ext == '.docx':
    from docx import Document
    doc = Document(str(in_path))
    text = '\n'.join(p.text for p in doc.paragraphs if p.text.strip())
elif ext == '.zip':
    with zipfile.ZipFile(str(in_path), 'r') as zf:
        names = [info.filename for info in zf.infolist() if not info.is_dir()]
    text = '\n'.join(names)
else:
    raise ValueError(f'unsupported extension: {ext}')

out_path.write_text(text, encoding='utf-8')
"""


async def parse_untrusted_file_in_sandbox(
    filename: str,
    data: bytes,
    *,
    executor: Optional[SandboxExecutor] = None,
    timeout_s: int = 30,
    memory_mb: int = 512,
) -> SandboxParsedFile:
    """经统一 SandboxExecutor 在强隔离容器内解析不可信上传文件。"""
    safe_name = validate_safe_filename(filename)
    validate_untrusted_upload(safe_name, data)

    sbx = executor if executor is not None else get_sandbox_executor()
    req = SandboxRequest(
        kind="file_parse",
        command=("python", "-c", _PARSER_SCRIPT, f"/in/{safe_name}"),
        input_files={safe_name: data},
        timeout_s=timeout_s,
        memory_mb=memory_mb,
    )
    result: SandboxResult = await sbx.run(req)

    content = ""
    if "parsed.txt" in result.artifacts:
        content = result.artifacts["parsed.txt"].decode("utf-8", errors="replace")
    elif "parsed.md" in result.artifacts:
        content = result.artifacts["parsed.md"].decode("utf-8", errors="replace")
    elif result.exit_code == 0:
        content = result.stdout

    return SandboxParsedFile(
        filename=safe_name,
        content=content,
        exit_code=result.exit_code,
        timed_out=result.timed_out,
        oom_killed=result.oom_killed,
        backend=result.backend,
    )
