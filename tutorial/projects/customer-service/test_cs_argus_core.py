"""客服与售后 Agent 基于 Argus 通用底座的完整集成测试（零反向耦合验证）。"""

from __future__ import annotations

import ast
import importlib.util
import sys
from datetime import date, timedelta
from pathlib import Path

from fastapi.testclient import TestClient

HERE = Path(__file__).resolve().parent
REPO_ROOT = HERE.parent.parent.parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))


def _load(alias: str, filename: str):
    if alias in sys.modules:
        return sys.modules[alias]
    spec = importlib.util.spec_from_file_location(alias, HERE / filename)
    mod = importlib.util.module_from_spec(spec)
    sys.modules[alias] = mod
    spec.loader.exec_module(mod)
    return mod


from cores.base import BaseRuleEngine, BaseSymbolicGate, GateResult  # noqa: E402
from cores.domains.registry import DomainPlugin  # noqa: E402

cs_gates = _load("cs_gates", "cs_gates.py")
policy_rag = _load("policy_rag", "policy_rag.py")
cs_graph = _load("cs_graph", "cs_graph.py")
cs_agent_mod = _load("cs_agent_core_mod", "agent.py")
cs_api = _load("cs_api_core_mod", "api.py")
cs_domain_plugin = _load("cs_domain_plugin", "domain_plugin.py")


class _JsonToolMockLLM:
    """模拟支持结构化工具规划的 LLM。"""

    def generate(self, prompt: str) -> str:
        if "客服工具规划器" in prompt:
            return '{"intent": "refund", "order_id": "ORD-1001", "refund_yuan": 30, "reason_type": "no_reason", "rationale": "用户申请退 30 元"}'
        return "好的，已为您办妥退款。"


class _BrokenMockLLM:
    def generate(self, prompt: str) -> str:
        raise RuntimeError("upstream 503")


def test_rule_engine_and_symbolic_gates_inherit_argus_core():
    engine = cs_gates.CustomerServiceRuleEngine()
    assert isinstance(engine, BaseRuleEngine)
    assert len(engine.config_hash) == 12
    assert len(engine.list_rules()) == 5

    refund_gate = cs_gates.RefundSymbolicGate(engine)
    assert isinstance(refund_gate, BaseSymbolicGate)

    res_ok = refund_gate.evaluate(
        {
            "category": "general",
            "reason_type": "no_reason",
            "delivered_on": date.today() - timedelta(days=2),
            "today": date.today(),
            "refund_cents": 10000,
            "refundable_cents": 20000,
            "has_valid_confirm_token": False,
        }
    )
    assert isinstance(res_ok, GateResult)
    assert res_ok.passed is True
    assert res_ok.details["config_hash"] == engine.config_hash

    res_large = refund_gate.evaluate(
        {
            "category": "general",
            "reason_type": "no_reason",
            "delivered_on": date.today() - timedelta(days=2),
            "today": date.today(),
            "refund_cents": 60000,
            "refundable_cents": 80000,
            "has_valid_confirm_token": False,
        }
    )
    assert res_large.passed is False
    assert res_large.error_code == "APPROVAL_REQUIRED"
    assert res_large.details["need_human"] is True

    promise_gate = cs_gates.ReplyPromiseGate(engine)
    res_promise = promise_gate.evaluate({"candidate_reply": "我们为您办理退一赔三！"})
    assert res_promise.passed is False
    assert res_promise.error_code == "UNAUTHORIZED_PROMISE"


def test_hybrid_bm25_policy_rag_and_citations():
    rag = policy_rag.PolicyRAGIndex.from_yaml()
    assert len(rag.docs) >= 10

    hits_ship = rag.search("无理由退货的运费谁出？")
    assert hits_ship and hits_ship[0].doc.policy_id == "P-SHIPPING-FEE"
    reply, pid = rag.format_grounded_reply(hits_ship)
    assert pid == "P-SHIPPING-FEE"
    assert "[CITE:P-SHIPPING-FEE]" in reply

    hits_inv = rag.search("电子发票怎么开？退货会红冲吗？")
    assert hits_inv and hits_inv[0].doc.policy_id == "P-INVOICE-RULE"

    hits_exact = rag.search("请解释 P-LOGISTICS-DELAY")
    assert hits_exact and hits_exact[0].doc.policy_id == "P-LOGISTICS-DELAY"


def test_langgraph_structured_tool_calling_and_fallback(tmp_path):
    db = tmp_path / "graph.db"
    agent = cs_agent_mod.CustomerServiceAgent(db, llm=_JsonToolMockLLM())
    agent.orders.seed_demo_orders()

    r = agent.handle_message(session_id="g-1", user_id="u1", message="帮我处理一下 ORD-1001 退三十块钱")
    assert r.status == "done"
    assert r.intent == "refund"
    assert r.order_id == "ORD-1001"
    assert len(r.rule_config_hash) == 12
    assert any(ev["kind"] == "tool_io" for ev in r.trace_events)

    # LLM 故障时自动降级到确定性规划器
    agent_fb = cs_agent_mod.CustomerServiceAgent(db, llm=_BrokenMockLLM())
    r2 = agent_fb.handle_message(session_id="g-2", user_id="u1", message="查一下 ORD-1001 物流")
    assert r2.status == "done"
    assert "ORD-1001" in r2.public_reply


def test_egress_gate_sse_streaming_audience_isolation(tmp_path, monkeypatch):
    monkeypatch.setenv("CS_ADMIN_TOKEN", "cs-secret-admin")
    app = cs_api.create_app(tmp_path / "sse.db", seed_demo=True)
    client = TestClient(app)

    # 1. 普通用户（即使伪造 X-User-Role: admin）绝不能看到 thought 或 action
    r_user = client.post(
        "/cs/chat/stream",
        json={"session_id": "sse-1", "user_id": "u1", "message": "查一下 ORD-1001 物流"},
        headers={"X-User-Role": "admin"},
    )
    assert r_user.status_code == 200
    body_user = r_user.text
    assert "event: status" in body_user
    assert "event: message" in body_user
    assert "event: done" in body_user
    assert "event: thought" not in body_user
    assert "event: action" not in body_user
    # 普通客户不得看到内部 LangGraph 节点名或工具函数名
    for leaked in ("ALIGNER", "PLANNER", "EXECUTOR", "REPORTER", "search_policy"):
        assert leaked not in body_user

    # 2. 携带服务端 CS_ADMIN_TOKEN 的管理员可以看到 thought 与 action
    r_admin = client.post(
        "/cs/chat/stream",
        json={"session_id": "sse-1", "user_id": "u1", "message": "退货运费谁出？"},
        headers={"X-Admin-Token": "cs-secret-admin"},
    )
    assert r_admin.status_code == 200
    body_admin = r_admin.text
    assert "event: thought" in body_admin
    assert "event: action" in body_admin
    assert "event: message" in body_admin
    # 内部编号仅保留在管理员 action 轨迹中，最终客户回答不得泄露 [CITE:...]
    assert "P-SHIPPING-FEE" in body_admin
    assert "[CITE:" not in body_user
    assert "[CITE:" not in body_admin

    # 3. 工作台 HTML 与规则列表接口
    assert client.get("/cs/workbench").status_code == 200
    assert "客服与售后 Agent 工作台" in client.get("/cs/workbench").text
    assert client.get("/cs/rules").status_code == 403
    r_rules = client.get("/cs/rules", headers={"X-Admin-Token": "cs-secret-admin"})
    assert r_rules.status_code == 200
    assert len(r_rules.json()["rules"]) == 5


def test_domain_plugin_contract_and_zero_cross_domain_coupling(tmp_path):
    plug = cs_domain_plugin.get_plugin(tmp_path / "plug.db", seed_demo=True)
    assert isinstance(plug, DomainPlugin)
    assert plug.name == "customer-service"
    assert len(plug.get_routers()) == 1
    assert "REPORTER" in plug.get_egress_spec().deliverable_nodes
    assert plug.matches_chat_request("argus-customer-service", "你好") is True
    assert plug.matches_chat_request("argus-hsa", "你好") is False

    # AST 静态守卫：本项目任何 .py 文件不得导入 domains.hsa 或 domains.legal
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
