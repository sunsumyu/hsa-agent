"""Regression tests for magic-byte and Zip Bomb guards on legal /parse-file."""

from __future__ import annotations

import io
import zipfile

from fastapi import FastAPI
from fastapi.testclient import TestClient

from domains.legal.api.routes.legal_chat import router
from domains.legal.api.routes.legal_litigation import router as litigation_router


def _build_client() -> TestClient:
    app = FastAPI()
    app.include_router(router)
    app.include_router(litigation_router)
    return TestClient(app)


def _make_zip(entries: dict[str, bytes]) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for name, content in entries.items():
            zf.writestr(name, content)
    return buf.getvalue()


def test_parse_file_rejects_fake_pdf_magic():
    client = _build_client()
    resp = client.post(
        "/legal/parse-file",
        files={"file": ("劳动合同.pdf", b"not-a-real-pdf", "application/pdf")},
    )
    assert resp.status_code == 400
    assert "magic" in resp.json()["detail"].lower()


def test_parse_file_rejects_zip_bomb_docx():
    client = _build_client()
    bomb = _make_zip({"word/document.xml": b"0" * (500 * 1024)})
    resp = client.post(
        "/legal/parse-file",
        files={
            "file": (
                "恶意合同.docx",
                bomb,
                "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
            )
        },
    )
    assert resp.status_code == 400
    assert "ratio" in resp.json()["detail"].lower()


def test_cross_check_files_rejects_fake_pdf_and_zip_bomb():
    client = _build_client()
    resp_pdf = client.post(
        "/legal/cross-check-files",
        files=[("files", ("证据1.pdf", b"not-a-pdf", "application/pdf"))],
    )
    assert resp_pdf.status_code == 400
    assert "magic" in resp_pdf.json()["detail"].lower()

    bomb = _make_zip({"word/document.xml": b"0" * (500 * 1024)})
    resp_docx = client.post(
        "/legal/cross-check-files",
        files=[
            (
                "files",
                (
                    "证据2.docx",
                    bomb,
                    "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
                ),
            )
        ],
    )
    assert resp_docx.status_code == 400
    assert "ratio" in resp_docx.json()["detail"].lower()
