"""采购与供应链 Agent 基于 Argus 通用底座的完整集成测试（零反向耦合验证）。"""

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

proc_gates = _load("proc_gates_mod", "proc_gates.py")
proc_rag = _load("proc_rag_mod", "proc_rag.py")
proc_api = _load("proc_api_mod", "proc_api.py")
proc_domain_plugin = _load("proc_domain_plugin_mod", "domain_plugin.py")


def test_proc_rule_engine_and_symbolic_gates_inherit_argus_core():
    engine = proc_gates.ProcurementRuleEngine()
    assert isinstance(engine, BaseRuleEngine)
    assert len(engine.config_hash) == 12
    assert len(engine.list_rules()) == 4

    pgate = proc_gates.PurchaseOrderSymbolicGate(engine)
    assert isinstance(pgate, BaseSymbolicGate)

    res_bl = pgate.evaluate({"vendor_name": "黑名单厂", "vendor_blacklisted": True, "qty": 10, "unit_price_cents": 100})
    assert isinstance(res_bl, GateResult) and res_bl.passed is False
    assert res_bl.error_code == "VENDOR_NOT_APPROVED"

    res_3w = pgate.evaluate({"vendor_name": "厂A", "qty": 10, "unit_price_cents": 100, "gr_qty": 8})
    assert res_3w.passed is False and res_3w.error_code == "THREE_WAY_QTY_MISMATCH"

    lgate = proc_gates.CompetitorLeakGate(engine)
    res_leak = lgate.evaluate({"candidate_reply": "参考供应商B报价", "competitor_quotes": {"供应商B": 12000}})
    assert res_leak.passed is False and res_leak.error_code == "COMPETITOR_QUOTE_LEAK"


def test_proc_bm25_policy_rag_and_egress_sse(tmp_path, monkeypatch):
    rag = proc_rag.ProcPolicyRAG.from_yaml()
    hits = rag.search("三单匹配 PO GR 发票怎么核对？")
    assert hits and hits[0].doc.doc_id == "PROC-THREE-WAY"

    monkeypatch.setenv("PROC_ADMIN_TOKEN", "proc-secret-admin")
    app = proc_api.create_app(tmp_path / "proc_sse.db")
    client = TestClient(app)

    r_user = client.post(
        "/proc/chat/stream",
        json={"session_id": "ps1", "user_id": "buyer-1", "message": "三单匹配规范是什么？"},
        headers={"X-User-Role": "admin"},
    )
    assert r_user.status_code == 200
    assert "event: message" in r_user.text
    assert "[CITE:PROC-THREE-WAY]" in r_user.text
    assert "event: thought" not in r_user.text
    assert "event: action" not in r_user.text

    r_admin = client.post(
        "/proc/chat/stream",
        json={"session_id": "ps1", "user_id": "buyer-1", "message": "超过 10 万大额采购怎么审批？"},
        headers={"X-Admin-Token": "proc-secret-admin"},
    )
    assert r_admin.status_code == 200
    assert "event: thought" in r_admin.text
    assert "event: action" in r_admin.text
    assert "[CITE:PROC-THRESHOLD-100K]" in r_admin.text

    assert client.get("/proc/workbench").status_code == 200
    assert client.get("/proc/rules").status_code == 403
    assert len(client.get("/proc/rules", headers={"X-Admin-Token": "proc-secret-admin"}).json()["rules"]) == 4


def test_proc_domain_plugin_and_zero_cross_domain_coupling(tmp_path):
    plug = proc_domain_plugin.get_plugin(tmp_path / "proc_plug.db")
    assert isinstance(plug, DomainPlugin)
    assert plug.name == "procurement"
    assert len(plug.get_routers()) == 1
    assert "REPORTER" in plug.get_egress_spec().deliverable_nodes
    assert plug.matches_chat_request("argus-procurement", "你好") is True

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
