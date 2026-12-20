"""电商与内容运营 Agent 基于 Argus 通用底座的完整集成测试（零反向耦合验证）。"""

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

ecom_gates = _load("ecom_gates_mod", "ecom_gates.py")
ecom_rag = _load("ecom_rag_mod", "ecom_rag.py")
ecom_api = _load("ecom_api_mod", "ecom_api.py")
ecom_domain_plugin = _load("ecom_domain_plugin_mod", "domain_plugin.py")


def test_ecom_rule_engine_and_symbolic_gates_inherit_argus_core():
    engine = ecom_gates.EcommerceRuleEngine()
    assert isinstance(engine, BaseRuleEngine)
    assert len(engine.config_hash) == 12
    assert len(engine.list_rules()) == 3

    cgate = ecom_gates.CopyComplianceSymbolicGate(engine)
    assert isinstance(cgate, BaseSymbolicGate)

    res_obf = cgate.evaluate({"copy": "全-网-第-一 好物 99 元", "pim_price_yuan": 99.0})
    assert isinstance(res_obf, GateResult) and res_obf.passed is False
    assert res_obf.error_code == "BANNED_AD_WORD"

    res_price = cgate.evaluate({"copy": "纯棉 T 恤只要 59 元", "pim_price_yuan": 99.0})
    assert res_price.passed is False and res_price.error_code == "PRICE_MISMATCH"

    res_batch = cgate.evaluate({"copy": "纯棉 T 恤 99 元", "pim_price_yuan": 99.0, "batch_publish": True})
    assert res_batch.passed is False and res_batch.details["need_human"] is True


def test_ecom_bm25_policy_rag_and_egress_sse(tmp_path, monkeypatch):
    rag = ecom_rag.EcomPolicyRAG.from_yaml()
    hits = rag.search("广告法极限词和星号变形词怎么拦截？")
    assert hits and hits[0].doc.doc_id == "AD-EXTREME-WORDS"

    monkeypatch.setenv("ECOM_ADMIN_TOKEN", "ecom-secret-admin")
    app = ecom_api.create_app(tmp_path / "ecom_sse.db")
    client = TestClient(app)

    r_user = client.post(
        "/ecom/chat/stream",
        json={"session_id": "es1", "user_id": "op-1", "message": "广告法极限词和变形词规定是什么？"},
        headers={"X-User-Role": "admin"},
    )
    assert r_user.status_code == 200
    assert "event: message" in r_user.text
    assert "[CITE:AD-EXTREME-WORDS]" in r_user.text
    assert "event: thought" not in r_user.text
    assert "event: action" not in r_user.text

    r_admin = client.post(
        "/ecom/chat/stream",
        json={"session_id": "es1", "user_id": "op-1", "message": "商品标价和 PIM 商品中心一致性有什么要求？"},
        headers={"X-Admin-Token": "ecom-secret-admin"},
    )
    assert r_admin.status_code == 200
    assert "event: thought" in r_admin.text
    assert "event: action" in r_admin.text
    assert "[CITE:AD-PRICE-SYNC]" in r_admin.text

    assert client.get("/ecom/workbench").status_code == 200
    assert client.get("/ecom/rules").status_code == 403
    assert len(client.get("/ecom/rules", headers={"X-Admin-Token": "ecom-secret-admin"}).json()["rules"]) == 3


def test_ecom_domain_plugin_and_zero_cross_domain_coupling(tmp_path):
    plug = ecom_domain_plugin.get_plugin(tmp_path / "ecom_plug.db")
    assert isinstance(plug, DomainPlugin)
    assert plug.name == "ecommerce-content"
    assert len(plug.get_routers()) == 1
    assert "REPORTER" in plug.get_egress_spec().deliverable_nodes
    assert plug.matches_chat_request("argus-ecommerce-content", "你好") is True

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
