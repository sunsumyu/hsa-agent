"""
tests/unit/test_domain_plugin_decoupling.py
===========================================
Contract tests verifying that the Argus generic base (`app/` + `cores/`)
is cleanly decoupled from `domains/hsa` and `domains/legal`, and supports
enabling/disabling any subset of domains via `ARGUS_ENABLED_DOMAINS`.
"""

from __future__ import annotations

import ast
import pathlib
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
from fastapi import FastAPI, Request

from cores.domains.registry import DomainRegistry


@pytest.fixture(autouse=True)
def _restore_domain_registry(monkeypatch):
    yield
    monkeypatch.delenv("ARGUS_ENABLED_DOMAINS", raising=False)
    DomainRegistry.reset()
    DomainRegistry.load_enabled_domains(force=True)
    from app.core.bootstrap import register_services
    from app.core.registry.archetype_registry import archetype_registry
    from app.core.registry.schema_registry import schema_registry

    register_services()
    DomainRegistry.register_all_services()
    schema_registry.reload()
    archetype_registry.reload()


def test_zero_domain_mode_loads_no_plugins(monkeypatch):
    monkeypatch.setenv("ARGUS_ENABLED_DOMAINS", "")
    plugins = DomainRegistry.load_enabled_domains(force=True)
    assert plugins == []
    assert DomainRegistry.match_chat_plugin(None, "民间借贷纠纷") is None
    assert DomainRegistry.match_chat_plugin("audit", "排查异常结算") is None
    assert DomainRegistry.collect_model_entries() == []
    assert DomainRegistry.get_eval_runner("legal_benchmark") is None

    app = FastAPI()
    assert DomainRegistry.mount_routers(app) == []


def test_legal_only_mode_excludes_hsa(monkeypatch):
    monkeypatch.setenv("ARGUS_ENABLED_DOMAINS", "legal")
    plugins = DomainRegistry.load_enabled_domains(force=True)
    assert [p.name for p in plugins] == ["legal"]
    assert DomainRegistry.match_chat_plugin("legal-agent", "借款合同纠纷") is not None
    assert DomainRegistry.match_chat_plugin("audit", "排查医保违规") is None
    assert any(m["id"] == "legal-agent" for m in DomainRegistry.collect_model_entries())


def test_hsa_only_mode_excludes_legal(monkeypatch):
    monkeypatch.setenv("ARGUS_ENABLED_DOMAINS", "hsa")
    plugins = DomainRegistry.load_enabled_domains(force=True)
    assert [p.name for p in plugins] == ["audit"]
    assert DomainRegistry.match_chat_plugin(None, "排查异常结算").name == "audit"
    assert DomainRegistry.collect_model_entries() == []


@pytest.mark.asyncio
async def test_chat_coordinator_handles_zero_domains_gracefully(monkeypatch):
    from app.api.chat_stream_coordinator import ChatStreamCoordinator

    monkeypatch.setenv("ARGUS_ENABLED_DOMAINS", "")
    DomainRegistry.load_enabled_domains(force=True)

    request = MagicMock(spec=Request)
    request.headers = {}
    request.query_params = {}
    request.client = SimpleNamespace(host="203.0.113.9")

    chunks = []
    async for pkt in ChatStreamCoordinator().coordinate_stream(
        request=request,
        background_tasks=MagicMock(),
        session_id="generic-base-test",
        model_id=None,
        message="hello",
        stream_format="sse",
    ):
        chunks.append(pkt)

    joined = "".join(chunks)
    assert "ARGUS_ENABLED_DOMAINS" in joined
    assert "event: done" in joined


def test_core_base_files_have_no_hardcoded_domain_imports():
    """Entire app/ and cores/ trees must have zero imports from domains.*."""
    repo_root = pathlib.Path(__file__).resolve().parents[2]
    forbidden_prefixes = (
        "domains.",
        "app.api.legal_",
        "app.api.routes.legal_",
        "app.orchestration",
        "app.agents",
        "app.reporting",
        "app.multi_agent",
        "app.skills.rules",
        "app.skills.schema",
        "app.skills.sql",
        "app.skills.federated",
    )
    offenders = []
    for root_dir in (repo_root / "app", repo_root / "cores"):
        for path in sorted(root_dir.rglob("*.py")):
            if "__pycache__" in path.parts:
                continue
            tree = ast.parse(path.read_text(encoding="utf-8"))
            for node in ast.walk(tree):
                if isinstance(node, ast.ImportFrom) and node.module:
                    if node.module.startswith(forbidden_prefixes):
                        offenders.append(f"{path.relative_to(repo_root)}:{node.lineno} from {node.module}")
                elif isinstance(node, ast.Import):
                    for alias in node.names:
                        if alias.name.startswith(forbidden_prefixes):
                            offenders.append(f"{path.relative_to(repo_root)}:{node.lineno} import {alias.name}")
    assert offenders == [], f"Base files must not hardcode domain imports: {offenders}"


def test_base_configs_and_routes_contain_no_project_specific_artifacts():
    repo_root = pathlib.Path(__file__).resolve().parents[2]
    configs_dir = repo_root / "configs"
    forbidden_configs = (
        "audit_governance.yaml",
        "audit_knowledge_base.json",
        "audit_thresholds.yaml",
        "expert_knowledge.yaml",
        "policy_registry.yaml",
        "routing_rules.yaml",
        "schema_registry.yaml",
        "rules",
    )
    leftover = [name for name in forbidden_configs if (configs_dir / name).exists()]
    assert leftover == [], f"Domain configs must live in domains/, not configs/: {leftover}"

    api_hits = []
    for path in sorted((repo_root / "app" / "api").rglob("*.py")):
        if "__pycache__" in path.parts:
            continue
        if "/ins-fqz" in path.read_text(encoding="utf-8"):
            api_hits.append(str(path.relative_to(repo_root)))
    assert api_hits == [], f"Base app/api must not contain /ins-fqz prefix: {api_hits}"
