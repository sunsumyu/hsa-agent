"""财务与审计 Agent 基于 Argus 通用底座的完整集成测试（零反向耦合验证）。"""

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

fin_gates = _load("fin_gates_mod", "fin_gates.py")
fin_rag = _load("fin_rag_mod", "fin_rag.py")
fin_agent_mod = _load("fin_agent_mod", "fin_agent.py")
fin_api = _load("fin_api_mod", "fin_api.py")
fin_domain_plugin = _load("fin_domain_plugin_mod", "domain_plugin.py")


class _JsonFinPlannerLLM:
    def generate(self, prompt: str) -> str:
        if "财务审计工具规划器" in prompt:
            return '{"intent": "rule_qa", "rationale": "检索差旅审批单号制度"}'
        return "差旅报销须绑定有效出差审批单号，否则自动转人工复核。"


class _BrokenFinLLM:
    def generate(self, prompt: str) -> str:
        raise RuntimeError("upstream 503")


def test_fin_rule_engine_and_symbolic_gates_inherit_argus_core():
    engine = fin_gates.FinanceRuleEngine()
    assert isinstance(engine, BaseRuleEngine)
    assert len(engine.config_hash) == 12
    assert len(engine.list_rules()) == 4

    rgate = fin_gates.ExpenseRowSymbolicGate(engine)
    assert isinstance(rgate, BaseSymbolicGate)

    res_title = rgate.evaluate({"row": {"invoice_id": "I1", "title": "错误公司", "cents": 1000, "category": "office"}})
    assert isinstance(res_title, GateResult)
    assert res_title.passed is False
    assert res_title.error_code == "TITLE_MISMATCH"
    assert res_title.details["need_human"] is False

    res_travel = rgate.evaluate({"row": {"invoice_id": "I2", "title": "示例科技有限公司", "cents": 20000, "category": "travel"}})
    assert res_travel.passed is False
    assert res_travel.error_code == "MISSING_TRAVEL_APPROVAL"
    assert res_travel.details["need_human"] is True

    cgate = fin_gates.FinClaimGate(engine)
    res_claim = cgate.evaluate({"candidate_reply": "可免审入账"})
    assert res_claim.passed is False
    assert res_claim.error_code == "UNSAFE_FIN_CLAIM"


def test_fin_hybrid_bm25_policy_rag_and_citations():
    rag = fin_rag.FinPolicyRAG.from_yaml()
    assert len(rag.docs) >= 6

    hits_travel = rag.search("差旅费用报销缺少审批单号怎么办？")
    assert hits_travel and hits_travel[0].doc.doc_id == "FIN-TRAVEL-REF"
    reply, doc_id = rag.format_grounded_reply(hits_travel)
    assert doc_id == "FIN-TRAVEL-REF"
    assert "[CITE:FIN-TRAVEL-REF]" in reply

    hits_exact = rag.search("查看 FIN-DEDUP-SUMMARY")
    assert hits_exact and hits_exact[0].doc.doc_id == "FIN-DEDUP-SUMMARY"


def test_fin_langgraph_structured_planner_and_fallback(tmp_path):
    db = tmp_path / "fin_g.db"
    agent = fin_agent_mod.FinanceAuditAgent(db, llm=_JsonFinPlannerLLM())

    r = agent.handle_message(session_id="fg1", user_id="f1", message="差旅报销需要什么附件？")
    assert r.status == "done"
    assert r.intent == "rule_qa"
    assert r.doc_id == "FIN-TRAVEL-REF"
    assert len(r.rule_config_hash) == 12
    assert any(ev["kind"] == "tool_io" for ev in r.trace_events)

    agent_fb = fin_agent_mod.FinanceAuditAgent(db, llm=_BrokenFinLLM())
    r2 = agent_fb.handle_message(session_id="fg2", user_id="f1", message="帮我对账示例发票", batch_id="B-FB")
    assert r2.status == "done"
    assert "32.20 元" in r2.public_reply


def test_fin_egress_gate_sse_streaming_and_workbench(tmp_path, monkeypatch):
    monkeypatch.setenv("FIN_ADMIN_TOKEN", "fin-secret-admin")
    app = fin_api.create_app(tmp_path / "fin_sse.db")
    client = TestClient(app)

    r_user = client.post(
        "/fin/chat/stream",
        json={"session_id": "fsse1", "user_id": "f1", "message": "帮我对账示例发票", "batch_id": "B-SSE"},
        headers={"X-User-Role": "admin"},
    )
    assert r_user.status_code == 200
    assert "event: status" in r_user.text
    assert "event: message" in r_user.text
    assert "event: done" in r_user.text
    assert "event: thought" not in r_user.text
    assert "event: action" not in r_user.text

    r_admin = client.post(
        "/fin/chat/stream",
        json={"session_id": "fsse1", "user_id": "f1", "message": "发票抬头核验规范是什么？"},
        headers={"X-Admin-Token": "fin-secret-admin"},
    )
    assert r_admin.status_code == 200
    assert "event: thought" in r_admin.text
    assert "event: action" in r_admin.text
    assert "[CITE:FIN-TITLE-CHECK]" in r_admin.text

    assert client.get("/fin/workbench").status_code == 200
    assert "财务与审计 Agent 工作台" in client.get("/fin/workbench").text
    assert client.get("/fin/rules").status_code == 403
    assert len(client.get("/fin/rules", headers={"X-Admin-Token": "fin-secret-admin"}).json()["rules"]) == 4


def test_fin_domain_plugin_contract_and_zero_cross_domain_coupling(tmp_path):
    plug = fin_domain_plugin.get_plugin(tmp_path / "fin_plug.db")
    assert isinstance(plug, DomainPlugin)
    assert plug.name == "finance-audit"
    assert len(plug.get_routers()) == 1
    assert "REPORTER" in plug.get_egress_spec().deliverable_nodes
    assert plug.matches_chat_request("argus-finance-audit", "你好") is True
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
