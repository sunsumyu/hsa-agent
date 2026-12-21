"""P0 修复回归测试：中文紧贴订单号、复合查询、剥离 [CITE:...] 机器标签、中文状态、缺失订单号追问。"""

from __future__ import annotations

import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

from agent import CustomerServiceAgent  # noqa: E402
from cs_graph import extract_order_id  # noqa: E402


def test_extract_order_id_adjacent_to_chinese():
    assert extract_order_id("查一下201809130101000001退货运费谁出", "") == "201809130101000001"
    assert extract_order_id("帮我退ORD-1001 10元", "") == "ORD-1001"
    assert extract_order_id("查一下xxx物流", "ORD-1001") == ""
    assert extract_order_id("这单退货运费谁出", "ORD-1001") == "ORD-1001"


def test_compound_policy_plus_order_and_clean_customer_reply(tmp_path):
    db = tmp_path / "cs_p0.db"
    agent = CustomerServiceAgent(db)
    agent.orders.seed_demo_orders()

    res = agent.handle_message(
        session_id="p0-1",
        user_id="u1",
        message="查一下ORD-1001退货运费谁出",
    )
    assert res.status == "done"
    assert res.order_id == "ORD-1001"
    assert res.policy_id == "P-SHIPPING-FEE"
    # 同时包含订单核实信息（中文状态）与自然中文政策名
    assert "ORD-1001" in res.public_reply
    assert "已完成" in res.public_reply
    assert "delivered" not in res.public_reply
    assert "《退货运费承担规则》" in res.public_reply
    # 严禁向客户泄露内部机器标签与内部编号
    assert "[CITE:" not in res.public_reply
    assert "P-SHIPPING-FEE" not in res.public_reply

    # 管理员级 trace_events 仍保留完整可追溯编号
    rag_events = [e for e in res.trace_events if e.get("kind") == "tool_io" and e.get("payload", {}).get("type") == "RAG_SEARCH"]
    order_events = [e for e in res.trace_events if e.get("kind") == "tool_io" and e.get("payload", {}).get("type") == "ORDER_LOOKUP"]
    assert rag_events and "P-SHIPPING-FEE" in str(rag_events[0])
    assert order_events and order_events[0]["payload"]["order_id"] == "ORD-1001"


def test_missing_order_id_returns_deterministic_prompt_without_llm_rewrite(tmp_path):
    class HallucinatingLLM:
        def generate(self, prompt: str) -> str:
            return '{"intent": "logistics", "order_id": "ORD-9999", "refund_yuan": 0, "reason_type": "no_reason"}'

    db = tmp_path / "cs_p0_miss.db"
    agent = CustomerServiceAgent(db, llm=HallucinatingLLM())
    agent.orders.seed_demo_orders()
    res = agent.handle_message(session_id="p0-2", user_id="u1", message="查一下xxx物流")
    assert res.status == "pending_human"
    assert "ORD-9999" not in res.public_reply
    assert "未识别到有效的订单号" in res.public_reply


def test_placeholder_order_id_xxx_from_llm_is_rejected_and_return_status_route(tmp_path):
    class PlaceholderLLM:
        def generate(self, prompt: str) -> str:
            return '{"intent": "logistics", "order_id": "XXX", "refund_yuan": 0, "reason_type": "no_reason"}'

    db = tmp_path / "cs_p1.db"
    agent = CustomerServiceAgent(db, llm=PlaceholderLLM())
    agent.orders.seed_demo_orders()

    r_miss = agent.handle_message(session_id="p1-1", user_id="u1", message="查一下xxx物流")
    assert r_miss.status == "pending_human"
    assert "未识别到有效的订单号" in r_miss.public_reply

    agent_det = CustomerServiceAgent(db)
    r_ret = agent_det.handle_message(session_id="p1-2", user_id="u1", message="查一下ORD-1001退货进度")
    assert r_ret.status == "done"
    assert r_ret.intent == "return_status"
    assert "ORD-1001" in r_ret.public_reply
    assert "已完成" in r_ret.public_reply
