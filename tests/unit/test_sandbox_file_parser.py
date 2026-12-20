"""Offline unit tests for app/core/documents/sandbox_file_parser.py."""

from __future__ import annotations

import io
import zipfile

import pytest

from app.core.documents.sandbox_file_parser import (
    parse_untrusted_file_in_sandbox,
    validate_untrusted_upload,
)
from app.core.sandbox import (
    FakeSandboxAdapter,
    SandboxInputRejectedError,
    SandboxRequest,
    SandboxResult,
)


def _make_zip(entries: dict[str, bytes], *, compress: bool = True) -> bytes:
    buf = io.BytesIO()
    comp = zipfile.ZIP_DEFLATED if compress else zipfile.ZIP_STORED
    with zipfile.ZipFile(buf, "w", compression=comp) as zf:
        for name, content in entries.items():
            zf.writestr(name, content)
    return buf.getvalue()


def test_accepts_valid_pdf_magic():
    assert validate_untrusted_upload("report.pdf", b"%PDF-1.7\nhello") == ".pdf"


def test_rejects_mismatched_magic_and_unsupported_ext():
    with pytest.raises(SandboxInputRejectedError):
        validate_untrusted_upload("fake.pdf", b"not-a-pdf-at-all")
    with pytest.raises(SandboxInputRejectedError):
        validate_untrusted_upload("evil.exe", b"MZ\x90\x00")


def test_rejects_zip_bomb_by_ratio():
    # 500 KB 全零文本压进几 KB → 压缩膨胀比远超 50x
    bomb = _make_zip({"zeros.txt": b"0" * (500 * 1024)})
    with pytest.raises(SandboxInputRejectedError, match="compression ratio"):
        validate_untrusted_upload("bomb.zip", bomb, max_compression_ratio=50.0)


def test_rejects_zip_path_traversal_and_too_many_entries():
    traversal = _make_zip({"../../etc/passwd": b"root:x:0:0"})
    with pytest.raises(SandboxInputRejectedError, match="unsafe archive entry"):
        validate_untrusted_upload("evil.docx", traversal)

    many = _make_zip({f"f{i}.txt": b"a" for i in range(10)})
    with pytest.raises(SandboxInputRejectedError, match="entry count"):
        validate_untrusted_upload("many.zip", many, max_archive_entries=5)


@pytest.mark.asyncio
async def test_parse_untrusted_file_routes_through_sandbox_executor():
    def _handler(req: SandboxRequest) -> SandboxResult:
        assert req.kind == "file_parse"
        assert "contract.pdf" in req.input_files
        return SandboxResult(
            exit_code=0,
            stdout="",
            stderr="",
            artifacts={"parsed.txt": "合同正文提取成功".encode("utf-8")},
            backend="fake",
        )

    parsed = await parse_untrusted_file_in_sandbox(
        "contract.pdf",
        b"%PDF-1.7\nbody",
        executor=FakeSandboxAdapter(handler=_handler),
    )
    assert parsed.filename == "contract.pdf"
    assert parsed.content == "合同正文提取成功"
    assert parsed.exit_code == 0
    assert parsed.backend == "fake"
