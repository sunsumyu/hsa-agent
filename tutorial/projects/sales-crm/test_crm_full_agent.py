"""销售与营销（CRM）完整 Agent 端到端测试（覆盖 L1–L6）。"""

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


crm_api = _load("crm_api_mod", "crm_api.py")
crm_agent_mod = _load("crm_agent_mod", "crm_agent.py")


class _BadSalesLLM:
    def generate(self, prompt: str) -> str:
        return "本方案保证稳赚，而且接近成本底价！"


def test_multiturn_lead_summary_quote_approval_and_isolation(tmp_path):
    db = tmp_path / "crm.db"
    agent = crm_agent_mod.SalesCRMAgent(db)
    agent.store.seed_demo_data()

    # 1. 查线索并记住 last_customer_id=CUST-101
    r1 = agent.handle_message(session_id="s1", user_id="rep-1", message="帮我总结 CUST-101 的跟进情况")
    assert r1.status == "done" and r1.customer_id == "CUST-101" and "星海制造" in r1.public_reply

    # 2. 延续上下文出常规报价（8.5 折 -> 直接生成草稿）
    r2 = agent.handle_message(session_id="s1", user_id="rep-1", message="按 8.5 折给 SAAS-STD 出报价")
    assert r2.status == "done" and r2.quote_id is not None and "850.00 元" in r2.public_reply
    assert "600" not in r2.public_reply

    # 3. 低于成本线（5 折）直接拦截
    r3 = agent.handle_message(session_id="s1", user_id="rep-1", message="按 5 折给 SAAS-STD 出报价")
    assert r3.status == "blocked"

    # 4. 低于 7 折但高于成本线（6.5 折）-> 转销售总监审批令牌
    r4 = agent.handle_message(session_id="s1", user_id="rep-1", message="按 6.5 折给 SAAS-STD 出报价")
    assert r4.status == "pending_human"
    tok = agent.store.issue_token("quote", "CUST-101:SAAS-STD:0.65")
    r5 = agent.handle_message(session_id="s1", user_id="rep-1", message="按 6.5 折给 SAAS-STD 出报价", confirm_token=tok)
    assert r5.status == "done" and r5.quote_id is not None

    # 5. 重放令牌拒绝
    r6 = agent.handle_message(session_id="s1", user_id="rep-1", message="按 6.5 折给 SAAS-STD 出报价", confirm_token=tok)
    assert r6.status == "blocked"

    # 6. 跨销售访问被拒
    r7 = agent.handle_message(session_id="s2", user_id="rep-1", message="查看 CUST-201")
    assert r7.status == "blocked"


def test_unsubscribe_campaign_approval_and_llm_scrub(tmp_path):
    db = tmp_path / "crm.db"
    agent = crm_agent_mod.SalesCRMAgent(db, llm=_BadSalesLLM())
    agent.store.seed_demo_data()

    agent.handle_message(session_id="s1", user_id="rep-1", message="请退订 alice@example.com")
    recipients = ["alice@example.com", "optout@example.com"] + [f"u{i}@example.com" for i in range(105)]
    pending = agent.handle_message(session_id="s1", user_id="rep-1", message="群发邮件营销", recipients=recipients)
    assert pending.status == "pending_human" and "105 人" in pending.public_reply

    tok = agent.store.issue_token("campaign", "count=105")
    approved = agent.handle_message(
        session_id="s1", user_id="rep-1", message="群发邮件营销", recipients=recipients, confirm_token=tok
    )
    assert approved.status == "done"
    assert "保证稳赚" not in approved.public_reply
    assert "成本底价" not in approved.public_reply


def test_crm_fastapi_endpoints_and_audit_chain(tmp_path, monkeypatch):
    db = tmp_path / "crm_api.db"
    app = crm_api.create_app(db_path=db, seed_demo=True)
    client = TestClient(app)

    assert client.get("/crm/health").json()["ok"] is True
    monkeypatch.delenv("CRM_ADMIN_TOKEN", raising=False)
    assert client.get("/crm/quotes").status_code == 503

    monkeypatch.setenv("CRM_ADMIN_TOKEN", "crm-secret")
    assert client.get("/crm/quotes", headers={"X-Admin-Token": "bad"}).status_code == 403

    r_ok = client.post(
        "/crm/chat",
        json={"session_id": "a1", "user_id": "rep-1", "message": "给 CUST-102 的 SAAS-PRO 按 8 折报价"},
    )
    assert r_ok.status_code == 200 and r_ok.json()["status"] == "done"
    assert len(client.get("/crm/quotes", headers={"X-Admin-Token": "crm-secret"}).json()["quotes"]) == 1

    verify = client.get("/crm/audit/verify", headers={"X-Admin-Token": "crm-secret"}).json()
    assert verify["valid"] is True and verify["entry_count"] == 1

    with closing(sqlite3.connect(db)) as conn:
        conn.execute("UPDATE crm_audit_log SET detail = 'tampered' WHERE seq = 1")
        conn.commit()
    assert client.get("/crm/audit/verify", headers={"X-Admin-Token": "crm-secret"}).json()["valid"] is False
