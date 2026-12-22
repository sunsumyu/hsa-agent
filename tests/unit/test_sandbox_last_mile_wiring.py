"""Offline contract tests for SandboxExecutor last-mile wiring:
1. Legal /parse-file & /cross-check-files route PDF/DOCX/ZIP through parse_untrusted_file_in_sandbox
   when a sandbox backend is configured or ARGUS_SANDBOX_REQUIRE_FILE_PARSE=true (Fail-Closed).
2. run_sandboxed_python_analysis is exported in HSA domain tools, discoverable via skill_registry,
   and gated by RBAC in AuditCoderAgent._resolve_coder_tools (senior/admin allowed, junior denied).
"""

from __future__ import annotations

import json

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.core.container import ServiceProvider
from app.core.registry.registry import SkillRegistry
from app.core.sandbox import (
    FakeSandboxAdapter,
    SandboxRequest,
    SandboxResult,
    configure_sandbox_executor,
)
from domains.hsa.agents.coder_agent import AuditCoderAgent
from domains.hsa.skills.federated import tools as hsa_tools_mod
from domains.legal.api.routes.legal_chat import router as legal_chat_router
from domains.legal.api.routes.legal_litigation import router as legal_litigation_router
from domains.legal.documents import sandbox_upload_bridge as bridge_mod


@pytest.fixture(autouse=True)
def _reset_sandbox_state(monkeypatch):
    configure_sandbox_executor(None)
    monkeypatch.delenv("ARGUS_SANDBOX_REQUIRE_FILE_PARSE", raising=False)
    yield
    configure_sandbox_executor(None)


def _build_legal_client() -> TestClient:
    app = FastAPI()
    app.include_router(legal_chat_router)
    app.include_router(legal_litigation_router)
    return TestClient(app)


def _forbid_host_parser(monkeypatch):
    def _boom(*args, **kwargs):
        raise AssertionError("Host extract_document_with_metadata must not be called when sandbox is active/required")

    monkeypatch.setattr(bridge_mod, "extract_document_with_metadata", _boom)


@pytest.mark.unit
def test_parse_file_routes_through_sandbox_when_configured(monkeypatch):
    _forbid_host_parser(monkeypatch)
    seen: list[SandboxRequest] = []

    def _handler(req: SandboxRequest) -> SandboxResult:
        seen.append(req)
        return SandboxResult(
            exit_code=0,
            stdout="",
            stderr="",
            artifacts={"parsed.txt": "第一条 甲方向乙方借款人民币100万元。".encode("utf-8")},
            backend="fake",
        )

    configure_sandbox_executor(FakeSandboxAdapter(handler=_handler))
    client = _build_legal_client()
    resp = client.post(
        "/legal/parse-file",
        files={"file": ("借款合同.pdf", b"%PDF-1.7\nfake-pdf-body", "application/pdf")},
    )
    assert resp.status_code == 200
    assert len(seen) == 1
    assert seen[0].kind == "file_parse"
    assert "upload.pdf" in seen[0].input_files
    body = resp.json()
    assert body["filename"] == "借款合同.pdf"
    assert body["clauses"]


@pytest.mark.unit
def test_cross_check_files_routes_through_sandbox_when_configured(monkeypatch):
    _forbid_host_parser(monkeypatch)
    seen: list[SandboxRequest] = []

    def _handler(req: SandboxRequest) -> SandboxResult:
        seen.append(req)
        return SandboxResult(
            exit_code=0,
            stdout="",
            stderr="",
            artifacts={"parsed.txt": "2024年1月10日 甲方交付借款50万元。".encode("utf-8")},
            backend="fake",
        )

    configure_sandbox_executor(FakeSandboxAdapter(handler=_handler))
    client = _build_legal_client()
    resp = client.post(
        "/legal/cross-check-files",
        files=[
            ("files", ("证据A.pdf", b"%PDF-1.7\nfirst", "application/pdf")),
            ("files", ("证据B.pdf", b"%PDF-1.7\nsecond", "application/pdf")),
        ],
    )
    assert resp.status_code == 200
    assert len(seen) == 2
    assert all(r.kind == "file_parse" for r in seen)
    assert len(resp.json()["files"]) == 2


@pytest.mark.unit
def test_required_sandbox_mode_fails_closed_with_503_when_no_backend(monkeypatch):
    _forbid_host_parser(monkeypatch)
    monkeypatch.setenv("ARGUS_SANDBOX_REQUIRE_FILE_PARSE", "true")
    client = _build_legal_client()

    resp1 = client.post(
        "/legal/parse-file",
        files={"file": ("合同.pdf", b"%PDF-1.7\nbody", "application/pdf")},
    )
    assert resp1.status_code == 503

    resp2 = client.post(
        "/legal/cross-check-files",
        files=[("files", ("证据.pdf", b"%PDF-1.7\nbody", "application/pdf"))],
    )
    assert resp2.status_code == 503


@pytest.mark.unit
@pytest.mark.parametrize(
    "result_kwargs,expected_fragment",
    [
        ({"exit_code": 124, "timed_out": True}, "超时"),
        ({"exit_code": 137, "oom_killed": True}, "内存"),
        ({"exit_code": 1}, "exit_code=1"),
    ],
)
def test_sandbox_parse_failure_does_not_fallback_to_host(monkeypatch, result_kwargs, expected_fragment):
    _forbid_host_parser(monkeypatch)
    adapter = FakeSandboxAdapter(
        handler=lambda _req: SandboxResult(stdout="", stderr="err", artifacts={}, backend="fake", **result_kwargs)
    )
    configure_sandbox_executor(adapter)
    client = _build_legal_client()

    resp = client.post(
        "/legal/parse-file",
        files={"file": ("合同.pdf", b"%PDF-1.7\nbody", "application/pdf")},
    )
    assert resp.status_code == 422
    assert expected_fragment in resp.json()["detail"]


@pytest.mark.unit
def test_skill_registry_and_coder_agent_wire_sandbox_tool_with_rbac(monkeypatch):
    # Ensure SkillRegistry discovers run_sandboxed_python_analysis from HSA domain tools module
    monkeypatch.setattr(
        ServiceProvider,
        "try_resolve",
        classmethod(lambda cls, key: (hsa_tools_mod,) if key == "domain_tools_modules" else None),
    )
    local_registry = SkillRegistry()
    tool_obj = local_registry.get_skill("run_sandboxed_python_analysis")
    assert tool_obj is not None
    assert tool_obj.name == "run_sandboxed_python_analysis"

    # Patch coder_agent's skill_registry reference to our isolated registry
    from domains.hsa.agents import coder_agent as coder_agent_mod

    monkeypatch.setattr(coder_agent_mod, "skill_registry", local_registry)
    coder = AuditCoderAgent()

    senior_names = {t.name for t in coder._resolve_coder_tools({"metadata": {"user_id": "senior_auditor"}})}
    admin_names = {t.name for t in coder._resolve_coder_tools({"metadata": {"user_id": "default_admin"}})}
    junior_names = {t.name for t in coder._resolve_coder_tools({"metadata": {"user_id": "jr_auditor"}})}

    assert "run_sandboxed_python_analysis" in senior_names
    assert "run_sandboxed_python_analysis" in admin_names
    assert "run_sandboxed_python_analysis" not in junior_names


@pytest.mark.unit
@pytest.mark.asyncio
async def test_registered_sandbox_tool_executes_and_fails_closed():
    tool_obj = hsa_tools_mod.run_sandboxed_python_analysis

    # Fail-Closed when no sandbox backend is configured
    raw_err = await tool_obj.ainvoke({"script_code": "print(1)"})
    parsed_err = json.loads(raw_err)
    assert parsed_err["ok"] is False
    assert parsed_err["error_type"] == "SandboxUnavailableError"

    # Succeeds when sandbox backend is configured
    configure_sandbox_executor(
        FakeSandboxAdapter(
            handler=lambda _req: SandboxResult(
                exit_code=0,
                stdout="done",
                stderr="",
                artifacts={"metrics.json": json.dumps({"anomaly_count": 3}).encode("utf-8")},
                backend="fake",
            )
        )
    )
    raw_ok = await tool_obj.ainvoke({"script_code": "print(1)", "snapshot_csv": "id,amt\n1,100\n"})
    parsed_ok = json.loads(raw_ok)
    assert parsed_ok["ok"] is True
    assert parsed_ok["metrics"] == {"anomaly_count": 3}
