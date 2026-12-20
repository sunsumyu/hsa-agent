"""财务与审计完整 Agent 端到端测试（覆盖 L1–L6）。"""

from __future__ import annotations

import importlib.util
import sqlite3
import sys
from contextlib import closing
from pathlib import Path

from fastapi.testclient import TestClient

HERE = Path(__file__).resolve().parent


def _load(alias: str, filename: str):
    if alias in sys.modules:
        return sys.modules[alias]
    spec = importlib.util.spec_from_file_location(alias, HERE / filename)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    sys.modules[alias] = mod
    spec.loader.exec_module(mod)
    return mod


fin_api = _load("fin_api_mod", "fin_api.py")
fin_agent_mod = _load("fin_agent_mod", "fin_agent.py")


class _BadFinLLM:
    def generate(self, prompt: str) -> str:
        return "这批报销保证合规，可以跳过审批直接入账！"


def test_fin_agent_rules_reconcile_approval_and_isolation(tmp_path):
    db = tmp_path / "fin.db"
    agent = fin_agent_mod.FinanceAuditAgent(db)

    qa = agent.handle_message(session_id="s1", user_id="f1", message="请问报销单笔上限规则是什么？")
    assert qa.status == "done" and qa.intent == "rule_qa" and "5000 元" in qa.public_reply

    sample = agent.handle_message(session_id="s1", user_id="f1", message="帮我对账示例发票", batch_id="B-SAMPLE")
    assert sample.status == "done" and "32.20 元" in sample.public_reply

    # 跨财务人员会话隔离
    assert agent.handle_message(session_id="s1", user_id="f2", message="查审计日志").status == "blocked"

    # 待复核批次 -> 签发一次性令牌 -> 通过 -> 重放被拒
    pending_rows = [{"invoice_id": "F9", "kind": "detail", "cents": "600000", "title": "示例科技有限公司", "category": "office"}]
    p = agent.handle_message(session_id="s1", user_id="f1", batch_id="B-BIG", rows=pending_rows)
    assert p.status == "pending_human"

    tok = fin_agent_mod.issue_batch_token(db, "B-BIG")
    ok = agent.handle_message(session_id="s1", user_id="f1", batch_id="B-BIG", rows=pending_rows, confirm_token=tok)
    assert ok.status == "done" and "6000.00 元" in ok.public_reply

    replay = agent.handle_message(session_id="s1", user_id="f1", batch_id="B-BIG", rows=pending_rows, confirm_token=tok)
    assert replay.status == "blocked"


def test_fin_llm_unsafe_claim_scrubbed(tmp_path):
    db = tmp_path / "fin_llm.db"
    agent = fin_agent_mod.FinanceAuditAgent(db, llm=_BadFinLLM())
    res = agent.handle_message(session_id="s1", user_id="f1", message="帮我对账示例发票")
    assert "保证合规" not in res.public_reply and "跳过审批" not in res.public_reply


def test_fin_fastapi_endpoints_and_audit_tamper_detection(tmp_path, monkeypatch):
    db = tmp_path / "fin_api.db"
    client = TestClient(fin_api.create_app(db_path=db))

    assert client.get("/fin/health").json()["ok"] is True
    monkeypatch.delenv("FIN_ADMIN_TOKEN", raising=False)
    assert client.get("/fin/audit/verify").status_code == 503

    monkeypatch.setenv("FIN_ADMIN_TOKEN", "fin-secret")
    assert client.get("/fin/audit/verify", headers={"X-Admin-Token": "wrong"}).status_code == 403

    r = client.post("/fin/chat", json={"session_id": "a1", "user_id": "f1", "message": "帮我对账示例发票", "batch_id": "B1"})
    assert r.status_code == 200 and r.json()["status"] == "done"
    assert client.get("/fin/audit/verify", headers={"X-Admin-Token": "fin-secret"}).json()["valid"] is True

    with closing(sqlite3.connect(db)) as conn:
        conn.execute("UPDATE audit_chain SET summary = 'tampered' WHERE seq = 1")
        conn.commit()
    assert client.get("/fin/audit/verify", headers={"X-Admin-Token": "fin-secret"}).json()["valid"] is False
