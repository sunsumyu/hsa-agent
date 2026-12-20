"""人力资源（HR）Agent 基于 Argus 通用底座的完整集成测试（零反向耦合验证）。"""

from __future__ import annotations

import ast
import importlib.util
import sys
from pathlib import Path

from fastapi.testclient import TestClient

HERE = Path(__file__).resolve().parent
REPO_ROOT = HERE.parent.parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))


def _load(alias: str, filename: str):
    if alias in sys.modules:
        return sys.modules[alias]
    spec = importlib.util.spec_from_file_location(alias, HERE / filename)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    sys.modules[alias] = mod
    spec.loader.exec_module(mod)
    return mod


from cores.base import BaseRuleEngine, BaseSymbolicGate, GateResult  # noqa: E402
from cores.domains.registry import DomainPlugin  # noqa: E402

hr_gates = _load("hr_gates_mod", "hr_gates.py")
hr_rag = _load("hr_rag_mod", "hr_rag.py")
hr_agent_mod = _load("hr_agent_mod", "hr_agent.py")
hr_api = _load("hr_api_mod", "hr_api.py")
hr_domain_plugin = _load("hr_domain_plugin_mod", "domain_plugin.py")


def test_hr_rule_engine_and_symbolic_gates_inherit_argus_core():
    engine = hr_gates.HRRuleEngine()
    assert isinstance(engine, BaseRuleEngine)
    assert len(engine.config_hash) == 12
    assert len(engine.list_rules()) == 3

    sgate = hr_gates.ScreeningSymbolicGate(engine)
    assert isinstance(sgate, BaseSymbolicGate)
    res_age = sgate.evaluate({"criteria": "只要 30岁以下 候选人"})
    assert isinstance(res_age, GateResult) and res_age.passed is False
    assert res_age.error_code == "AGE_DISCRIMINATION"

    vgate = hr_gates.HRPolicyVersionGate(engine)
    assert vgate.evaluate({"policy_version": "2024-old"}).passed is False
    assert vgate.evaluate({"policy_version": "2026-v1"}).passed is True

    pgate = hr_gates.HRPIIGate(engine)
    res_pii = pgate.evaluate({"candidate_text": "手机 13911112222 证件 11010119900101123X"})
    assert res_pii.passed is False
    assert "13911112222" not in res_pii.details["masked_text"]
    assert "11010119900101123X" not in res_pii.details["masked_text"]


def test_hr_versioned_bm25_handbook_rag_and_citations():
    rag = hr_rag.HRHandbookRAG.from_yaml()
    assert len(rag.docs) >= 6

    hits = rag.search("试用期多久转正？", policy_version="2026-v1")
    assert hits and hits[0].doc.doc_id == "HR-PROBATION-PASS"
    reply, doc_id = rag.format_grounded_reply(hits)
    assert doc_id == "HR-PROBATION-PASS"
    assert "[CITE:HR-PROBATION-PASS@2026-v1]" in reply

    # 错误版本返回空
    assert rag.search("试用期多久转正？", policy_version="2023-old") == []


def test_hr_egress_gate_sse_streaming_and_workbench(tmp_path, monkeypatch):
    monkeypatch.setenv("HR_ADMIN_TOKEN", "hr-secret-admin")
    app = hr_api.create_app(tmp_path / "hr_sse.db")
    client = TestClient(app)

    r_user = client.post(
        "/hr/chat/stream",
        json={"session_id": "hsse1", "user_id": "hr-1", "message": "病假需要医院证明吗？", "policy_version": "2026-v1"},
        headers={"X-User-Role": "admin"},
    )
    assert r_user.status_code == 200
    assert "event: status" in r_user.text
    assert "event: message" in r_user.text
    assert "event: done" in r_user.text
    assert "event: thought" not in r_user.text
    assert "event: action" not in r_user.text
    assert "[CITE:HR-SICK-LEAVE@2026-v1]" in r_user.text

    r_admin = client.post(
        "/hr/chat/stream",
        json={"session_id": "hsse1", "user_id": "hr-1", "message": "离职需要提前几天？"},
        headers={"X-Admin-Token": "hr-secret-admin"},
    )
    assert r_admin.status_code == 200
    assert "event: thought" in r_admin.text
    assert "event: action" in r_admin.text
    assert "[CITE:HR-OFFBOARDING@2026-v1]" in r_admin.text

    assert client.get("/hr/workbench").status_code == 200
    assert client.get("/hr/rules").status_code == 403
    assert len(client.get("/hr/rules", headers={"X-Admin-Token": "hr-secret-admin"}).json()["rules"]) == 3


def test_hr_domain_plugin_and_zero_cross_domain_coupling(tmp_path):
    plug = hr_domain_plugin.get_plugin(tmp_path / "hr_plug.db")
    assert isinstance(plug, DomainPlugin)
    assert plug.name == "hr"
    assert len(plug.get_routers()) == 1
    assert "REPORTER" in plug.get_egress_spec().deliverable_nodes
    assert plug.matches_chat_request("argus-hr", "你好") is True

    for py_file in HERE.glob("*.py"):
        if py_file.name.startswith("test_"):
            continue
        tree = ast.parse(py_file.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    assert not alias.name.startswith("domains."), f"{py_file.name} 违规导入 {alias.name}"
            elif isinstance(node, ast.ImportFrom) and node.module:
                assert not node.module.startswith("domains."), f"{py_file.name} 违规导入 {node.module}"
