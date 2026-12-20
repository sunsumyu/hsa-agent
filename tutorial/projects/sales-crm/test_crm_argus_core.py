"""销售与营销（CRM）Agent 基于 Argus 通用底座的完整集成测试（零反向耦合验证）。"""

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

crm_gates = _load("crm_gates_mod", "crm_gates.py")
crm_rag = _load("crm_rag_mod", "crm_rag.py")
crm_agent_mod = _load("crm_agent_mod", "crm_agent.py")
crm_api = _load("crm_api_mod", "crm_api.py")
crm_domain_plugin = _load("crm_domain_plugin_mod", "domain_plugin.py")


class _JsonCRMPlannerLLM:
    def generate(self, prompt: str) -> str:
        if "CRM 工具规划器" in prompt:
            return '{"intent": "quote", "customer_id": "CUST-101", "sku": "SAAS-STD", "discount_rate": 0.85, "rationale": "为星海制造按8.5折报价"}'
        return "已为星海制造生成标准版 8.5 折报价草稿（850.00 元）。"


class _BrokenCRMLLM:
    def generate(self, prompt: str) -> str:
        raise RuntimeError("upstream 503")


def test_crm_rule_engine_and_symbolic_gates_inherit_argus_core():
    engine = crm_gates.CRMRuleEngine()
    assert isinstance(engine, BaseRuleEngine)
    assert len(engine.config_hash) == 12
    assert len(engine.list_rules()) == 4

    qgate = crm_gates.QuoteSymbolicGate(engine)
    assert isinstance(qgate, BaseSymbolicGate)

    res_floor = qgate.evaluate(
        {"list_price_cents": 100000, "discount_rate": 0.50, "cost_floor_cents": 60000, "director_approved": True}
    )
    assert isinstance(res_floor, GateResult)
    assert res_floor.passed is False
    assert res_floor.error_code == "BELOW_COST_FLOOR"

    res_dir = qgate.evaluate(
        {"list_price_cents": 100000, "discount_rate": 0.65, "cost_floor_cents": 60000, "director_approved": False}
    )
    assert res_dir.passed is False
    assert res_dir.error_code == "DIRECTOR_APPROVAL_REQUIRED"
    assert res_dir.details["need_human"] is True

    cgate = crm_gates.CampaignSymbolicGate(engine)
    res_camp = cgate.evaluate({"eligible_count": 120, "campaign_approved": False})
    assert res_camp.passed is False
    assert res_camp.details["need_human"] is True

    claim_gate = crm_gates.CRMClaimGate(engine)
    res_claim = claim_gate.evaluate({"candidate_reply": "我们承诺零风险收益！"})
    assert res_claim.passed is False
    assert res_claim.error_code == "COMPLIANCE_CLAIM_BLOCKED"


def test_crm_hybrid_bm25_playbook_rag_and_citations():
    rag = crm_rag.CRMPlaybookRAG.from_yaml()
    assert len(rag.docs) >= 8

    hits_sla = rag.search("标准版交付周期和 SLA 是多少？")
    assert hits_sla and hits_sla[0].doc.doc_id == "PB-SLA-DELIVERY"
    reply, doc_id = rag.format_grounded_reply(hits_sla)
    assert doc_id == "PB-SLA-DELIVERY"
    assert "[CITE:PB-SLA-DELIVERY]" in reply

    hits_exact = rag.search("查一下 PB-CONTRACT-NET30")
    assert hits_exact and hits_exact[0].doc.doc_id == "PB-CONTRACT-NET30"


def test_crm_langgraph_structured_tool_calling_and_fallback(tmp_path):
    db = tmp_path / "crm_g.db"
    agent = crm_agent_mod.SalesCRMAgent(db, llm=_JsonCRMPlannerLLM())
    agent.store.seed_demo_data()

    r = agent.handle_message(session_id="g1", user_id="rep-1", message="帮我给星海制造出个 85 折报价")
    assert r.status == "done"
    assert r.intent == "quote"
    assert r.quote_id is not None
    assert len(r.rule_config_hash) == 12
    assert any(ev["kind"] == "tool_io" for ev in r.trace_events)

    agent_fb = crm_agent_mod.SalesCRMAgent(db, llm=_BrokenCRMLLM())
    r2 = agent_fb.handle_message(session_id="g2", user_id="rep-1", message="免费试用与 POC 周期怎么规定？")
    assert r2.status == "done"
    assert r2.doc_id == "PB-TRIAL-POC"
    assert "[CITE:PB-TRIAL-POC]" in r2.public_reply


def test_crm_egress_gate_sse_streaming_and_workbench(tmp_path, monkeypatch):
    monkeypatch.setenv("CRM_ADMIN_TOKEN", "crm-secret-admin")
    app = crm_api.create_app(tmp_path / "crm_sse.db", seed_demo=True)
    client = TestClient(app)

    # 1. 普通用户（即使伪造 X-User-Role: admin）看不到 thought 或 action
    r_user = client.post(
        "/crm/chat/stream",
        json={"session_id": "sse1", "user_id": "rep-1", "message": "帮我总结 CUST-101 进展"},
        headers={"X-User-Role": "admin"},
    )
    assert r_user.status_code == 200
    assert "event: status" in r_user.text
    assert "event: message" in r_user.text
    assert "event: done" in r_user.text
    assert "event: thought" not in r_user.text
    assert "event: action" not in r_user.text

    # 2. 携带 CRM_ADMIN_TOKEN 的管理员可见 thought 与 action
    r_admin = client.post(
        "/crm/chat/stream",
        json={"session_id": "sse1", "user_id": "rep-1", "message": "交付周期与 SLA 规范是什么？"},
        headers={"X-Admin-Token": "crm-secret-admin"},
    )
    assert r_admin.status_code == 200
    assert "event: thought" in r_admin.text
    assert "event: action" in r_admin.text
    assert "[CITE:PB-SLA-DELIVERY]" in r_admin.text

    # 3. 工作台与规则接口
    assert client.get("/crm/workbench").status_code == 200
    assert "销售与营销（CRM）Agent 工作台" in client.get("/crm/workbench").text
    assert client.get("/crm/rules").status_code == 403
    assert len(client.get("/crm/rules", headers={"X-Admin-Token": "crm-secret-admin"}).json()["rules"]) == 4


def test_crm_domain_plugin_contract_and_zero_cross_domain_coupling(tmp_path):
    plug = crm_domain_plugin.get_plugin(tmp_path / "crm_plug.db", seed_demo=True)
    assert isinstance(plug, DomainPlugin)
    assert plug.name == "sales-crm"
    assert len(plug.get_routers()) == 1
    assert "REPORTER" in plug.get_egress_spec().deliverable_nodes
    assert plug.matches_chat_request("argus-sales-crm", "你好") is True
    assert plug.matches_chat_request("argus-hsa", "你好") is False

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
