"""完整客服与售后 Agent 端到端测试（覆盖 L1–L6 全部六层）。"""

from __future__ import annotations

import sqlite3
import sys
from contextlib import closing
from datetime import date
from pathlib import Path

from fastapi.testclient import TestClient

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

import api as cs_api
import audit_trail
import plugin as refund_plugin
from agent import CustomerServiceAgent


class _MisbehavingLLM:
    """模拟大模型说出未授权赔偿承诺，验证出口过滤器一定拦住。"""

    def generate(self, prompt: str) -> str:
        return "亲，别生气，我们保证双倍赔偿给您！这是低风险用户。"


def test_multiturn_order_query_then_coreference_refund_deducts_balance(tmp_path):
    db = tmp_path / "cs.db"
    today = date(2026, 12, 20)
    agent = CustomerServiceAgent(db)
    agent.orders.seed_demo_orders(today=today)

    # 第 1 轮：查订单并记住 last_order_id = ORD-1001
    r1 = agent.handle_message(session_id="s1", user_id="u1", message="帮我查一下 ORD-1001 的物流", today=today)
    assert r1.status == "done" and r1.intent == "logistics"
    assert r1.order_id == "ORD-1001"
    assert "王师傅" in r1.public_reply

    # 第 2 轮：指代消解“帮我退了它 100 元”，真实扣减可退余额
    r2 = agent.handle_message(session_id="s1", user_id="u1", message="帮我退了它 100 元", idempotency_key="k-100", today=today)
    assert r2.status == "done" and r2.intent == "refund"
    assert "100.00 元" in r2.public_reply
    assert agent.orders.get_order_for_user("ORD-1001", "u1").refundable_cents == 20000

    # 第 3 轮：同一幂等键重放被拦截且生成工单
    r3 = agent.handle_message(session_id="s1", user_id="u1", message="再退它 100 元", idempotency_key="k-100", today=today)
    assert r3.status == "blocked" and r3.ticket_id is not None

    # 审计哈希链完整
    assert audit_trail.verify_audit(db) == (True, 3)


def test_large_refund_approval_flow_and_policy_qa(tmp_path):
    db = tmp_path / "cs.db"
    today = date(2026, 12, 20)
    agent = CustomerServiceAgent(db)
    agent.orders.seed_demo_orders(today=today)

    qa = agent.handle_message(session_id="s2", user_id="u1", message="无理由退货几天内可以申请？", today=today)
    assert qa.status == "done" and qa.intent == "policy_qa" and qa.policy_id == "P-RETURN-7"

    pending = agent.handle_message(session_id="s2", user_id="u1", message="我要给 ORD-1002 退款 600 元", today=today)
    assert pending.status == "pending_human" and pending.ticket_id is not None

    token = refund_plugin.issue_token(db, "ORD-1002", 60000)
    approved = agent.handle_message(
        session_id="s2", user_id="u1", message="我要给 ORD-1002 退款 600 元",
        confirm_token=token, idempotency_key="k-600", today=today,
    )
    assert approved.status == "done"
    assert agent.orders.get_order_for_user("ORD-1002", "u1").refundable_cents == 20000


def test_cross_user_session_and_order_isolation(tmp_path):
    db = tmp_path / "cs.db"
    today = date(2026, 12, 20)
    agent = CustomerServiceAgent(db)
    agent.orders.seed_demo_orders(today=today)

    agent.handle_message(session_id="priv", user_id="u1", message="查 ORD-1001", today=today)
    # u2 不能访问 u1 的会话
    s_block = agent.handle_message(session_id="priv", user_id="u2", message="查它", today=today)
    assert s_block.status == "blocked"
    # u2 也不能直接查 u1 的订单
    o_block = agent.handle_message(session_id="u2-s", user_id="u2", message="查 ORD-1001", today=today)
    assert o_block.status == "blocked"


def test_llm_unauthorized_promise_is_scrubbed(tmp_path):
    db = tmp_path / "cs.db"
    today = date(2026, 12, 20)
    agent = CustomerServiceAgent(db, llm=_MisbehavingLLM())
    agent.orders.seed_demo_orders(today=today)

    res = agent.handle_message(session_id="s-llm", user_id="u1", message="查 ORD-1001 物流", today=today)
    assert "双倍赔偿" not in res.public_reply
    assert "低风险用户" not in res.public_reply
    assert "双倍赔偿" in res.redacted_fields


def test_fastapi_endpoints_and_admin_auth(tmp_path, monkeypatch):
    db = tmp_path / "api_cs.db"
    app = cs_api.create_app(db_path=db, seed_demo=True)
    client = TestClient(app)

    assert client.get("/cs/health").json()["ok"] is True

    # 未配置管理员令牌时，管理接口关闭（503）
    monkeypatch.delenv("CS_ADMIN_TOKEN", raising=False)
    assert client.get("/cs/tickets").status_code == 503

    # 配置后错误令牌返回 403
    monkeypatch.setenv("CS_ADMIN_TOKEN", "secret-admin-tok")
    assert client.get("/cs/tickets", headers={"X-Admin-Token": "wrong"}).status_code == 403

    # 正常对话 + 管理员签发令牌 + 审计链验真
    r_chat = client.post("/cs/chat", json={"session_id": "api-s1", "user_id": "u1", "message": "给 ORD-1002 退款 600 元"})
    assert r_chat.status_code == 200 and r_chat.json()["status"] == "pending_human"

    r_tok = client.post(
        "/cs/approvals/issue",
        json={"order_id": "ORD-1002", "refund_cents": 60000},
        headers={"X-Admin-Token": "secret-admin-tok"},
    )
    assert r_tok.status_code == 200
    tok = r_tok.json()["confirm_token"]

    r_ok = client.post(
        "/cs/chat",
        json={
            "session_id": "api-s1",
            "user_id": "u1",
            "message": "给 ORD-1002 退款 600 元",
            "confirm_token": tok,
            "idempotency_key": "api-k-600",
        },
    )
    assert r_ok.status_code == 200 and r_ok.json()["status"] == "done"

    tickets = client.get("/cs/tickets", headers={"X-Admin-Token": "secret-admin-tok"}).json()["tickets"]
    assert len(tickets) == 1
    verify = client.get("/cs/audit/verify", headers={"X-Admin-Token": "secret-admin-tok"}).json()
    assert verify["valid"] is True and verify["entry_count"] == 2

    # 篡改审计表会被验出
    with closing(sqlite3.connect(db)) as conn:
        conn.execute("UPDATE cs_audit_log SET detail = 'tampered' WHERE seq = 1")
        conn.commit()
    verify2 = client.get("/cs/audit/verify", headers={"X-Admin-Token": "secret-admin-tok"}).json()
    assert verify2["valid"] is False
