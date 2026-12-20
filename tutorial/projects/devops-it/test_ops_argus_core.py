"""研发与 IT 运维 Agent 基于 Argus 通用底座的完整集成测试（零反向耦合验证）。"""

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

ops_gates = _load("ops_gates_mod", "ops_gates.py")
ops_rag = _load("ops_rag_mod", "ops_rag.py")
ops_agent_mod = _load("ops_agent_mod", "ops_agent.py")
ops_api = _load("ops_api_mod", "ops_api.py")
ops_domain_plugin = _load("ops_domain_plugin_mod", "domain_plugin.py")


class _JsonOpsPlannerLLM:
    def generate(self, prompt: str) -> str:
        if "SRE 运维工具规划器" in prompt:
            return '{"intent": "runbook_qa", "env": "prod", "service": "payment-api", "rationale": "检索 OOM 排障手册"}'
        return "请按手册核查 OOMKilled 并保留现场日志。"


class _BrokenOpsLLM:
    def generate(self, prompt: str) -> str:
        raise RuntimeError("upstream 503")


def test_ops_rule_engine_and_symbolic_gates_inherit_argus_core():
    engine = ops_gates.OpsRuleEngine()
    assert isinstance(engine, BaseRuleEngine)
    assert len(engine.config_hash) == 12
    assert len(engine.list_rules()) == 3

    cgate = ops_gates.OpsCommandSymbolicGate(engine)
    assert isinstance(cgate, BaseSymbolicGate)

    res_bad = cgate.evaluate({"env": "dev", "command": "kubectl delete namespace prod", "oncall_approved": True})
    assert isinstance(res_bad, GateResult)
    assert res_bad.passed is False
    assert res_bad.error_code == "FORBIDDEN_COMMAND"

    res_prod = cgate.evaluate({"env": "prod", "command": "kubectl scale deploy/payment-api --replicas=5", "oncall_approved": False})
    assert res_prod.passed is False
    assert res_prod.error_code == "PROD_APPROVAL_REQUIRED"
    assert res_prod.details["need_human"] is True

    sgate = ops_gates.OpsSecretScrubGate(engine)
    res_sec = sgate.evaluate({"candidate_text": "Authorization: Bearer abcdef1234567890 password=mysecret"})
    assert res_sec.passed is False
    assert "abcdef1234567890" not in res_sec.details["scrubbed_text"]
    assert "mysecret" not in res_sec.details["scrubbed_text"]


def test_ops_hybrid_bm25_runbook_rag_and_citations():
    rag = ops_rag.OpsRunbookRAG.from_yaml()
    assert len(rag.docs) >= 8

    hits_oom = rag.search("容器 OOMKilled 内存溢出怎么排查？")
    assert hits_oom and hits_oom[0].doc.doc_id == "RB-OOM-KILL"
    reply, doc_id = rag.format_grounded_reply(hits_oom)
    assert doc_id == "RB-OOM-KILL"
    assert "[CITE:RB-OOM-KILL]" in reply

    hits_exact = rag.search("查看 RB-TLS-EXPIRE")
    assert hits_exact and hits_exact[0].doc.doc_id == "RB-TLS-EXPIRE"


def test_ops_langgraph_structured_planner_and_fallback(tmp_path):
    db = tmp_path / "ops_g.db"
    agent = ops_agent_mod.DevOpsAgent(db, llm=_JsonOpsPlannerLLM())
    agent.store.seed_demo_data()

    r = agent.handle_message(session_id="og1", user_id="eng-1", message="容器 OOMKilled 了怎么办？")
    assert r.status == "done"
    assert r.intent == "runbook_qa"
    assert r.doc_id == "RB-OOM-KILL"
    assert len(r.rule_config_hash) == 12
    assert any(ev["kind"] == "tool_io" for ev in r.trace_events)

    agent_fb = ops_agent_mod.DevOpsAgent(db, llm=_BrokenOpsLLM())
    r2 = agent_fb.handle_message(session_id="og2", user_id="eng-1", message="节点磁盘空间满了怎么清理？")
    assert r2.status == "done"
    assert r2.doc_id == "RB-DISK-FULL"
    assert "[CITE:RB-DISK-FULL]" in r2.public_reply


def test_ops_egress_gate_sse_streaming_and_workbench(tmp_path, monkeypatch):
    monkeypatch.setenv("OPS_ADMIN_TOKEN", "ops-secret-admin")
    app = ops_api.create_app(tmp_path / "ops_sse.db", seed_demo=True)
    client = TestClient(app)

    r_user = client.post(
        "/ops/chat/stream",
        json={"session_id": "osse1", "user_id": "eng-1", "env": "prod", "command": "kubectl get pods"},
        headers={"X-User-Role": "admin"},
    )
    assert r_user.status_code == 200
    assert "event: status" in r_user.text
    assert "event: message" in r_user.text
    assert "event: done" in r_user.text
    assert "event: thought" not in r_user.text
    assert "event: action" not in r_user.text

    r_admin = client.post(
        "/ops/chat/stream",
        json={"session_id": "osse1", "user_id": "eng-1", "message": "数据库连接池耗尽怎么处理？"},
        headers={"X-Admin-Token": "ops-secret-admin"},
    )
    assert r_admin.status_code == 200
    assert "event: thought" in r_admin.text
    assert "event: action" in r_admin.text
    assert "[CITE:RB-DB-POOL]" in r_admin.text

    assert client.get("/ops/workbench").status_code == 200
    assert "研发与 IT 运维 Agent 工作台" in client.get("/ops/workbench").text
    assert client.get("/ops/rules").status_code == 403
    assert len(client.get("/ops/rules", headers={"X-Admin-Token": "ops-secret-admin"}).json()["rules"]) == 3


def test_ops_domain_plugin_contract_and_zero_cross_domain_coupling(tmp_path):
    plug = ops_domain_plugin.get_plugin(tmp_path / "ops_plug.db", seed_demo=True)
    assert isinstance(plug, DomainPlugin)
    assert plug.name == "devops-it"
    assert len(plug.get_routers()) == 1
    assert "REPORTER" in plug.get_egress_spec().deliverable_nodes
    assert plug.matches_chat_request("argus-devops-it", "你好") is True
    assert plug.matches_chat_request("argus-legal", "你好") is False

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
