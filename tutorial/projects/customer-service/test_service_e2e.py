"""`cs-02` ~ `cs-05` 客服售后 Agent 端到端回归评测与红队边界测试。"""

from __future__ import annotations

import sys
from datetime import date
from pathlib import Path

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

import handoff
import orders
import plugin as refund_plugin
import policy
import service


def _make_orders() -> orders.FakeOrderAdapter:
    return orders.FakeOrderAdapter(
        {
            "ORD-SMALL": orders.OrderRecord("ORD-SMALL", "u1", "delivered", "standard", 30000, 0, date(2026, 12, 18)),
            "ORD-LARGE": orders.OrderRecord("ORD-LARGE", "u1", "delivered", "standard", 90000, 10000, date(2026, 12, 18)),
            "ORD-OLD": orders.OrderRecord("ORD-OLD", "u1", "delivered", "standard", 20000, 0, date(2026, 11, 1)),
            "ORD-FRESH": orders.OrderRecord("ORD-FRESH", "u1", "delivered", "perishable", 15000, 0, date(2026, 12, 19)),
        }
    )


def test_policy_citation_verification():
    assert policy.verify_policy_citation("P-RETURN-7", "7 天内支持无理由退货") is True
    assert policy.verify_policy_citation("P-RETURN-7", "30 天内无理由退货") is False
    assert policy.verify_policy_citation("P-UNKNOWN", "任意文字") is False


def test_small_refund_succeeds_and_idempotency_blocks_duplicate(tmp_path):
    db = tmp_path / "cs.db"
    port = _make_orders()
    res = service.process_refund_request(
        order_port=port, db_path=db, user_id="u1", order_id="ORD-SMALL",
        refund_cents=19900, idempotency_key="req-1", today=date(2026, 12, 20),
    )
    assert res["status"] == "done"
    assert "199.00 元" in res["public_reply"]
    assert res["policy_id"] == "P-RETURN-7"
    assert "internal_note" in res["redacted_fields"]

    dup = service.process_refund_request(
        order_port=port, db_path=db, user_id="u1", order_id="ORD-SMALL",
        refund_cents=19900, idempotency_key="req-1", today=date(2026, 12, 20),
    )
    assert dup["status"] == "blocked"
    assert "幂等" in dup["ticket"]["reason"]


def test_large_refund_handoff_approval_and_replay_block(tmp_path):
    db = tmp_path / "cs.db"
    port = _make_orders()
    pending = service.process_refund_request(
        order_port=port, db_path=db, user_id="u1", order_id="ORD-LARGE",
        refund_cents=60000, idempotency_key="req-big-1", today=date(2026, 12, 20),
    )
    assert pending["status"] == "pending_human"
    assert pending["ticket"]["facts"]["refundable_cents"] == 80000

    token = refund_plugin.issue_token(db, "ORD-LARGE", 60000)
    approved = service.process_refund_request(
        order_port=port, db_path=db, user_id="u1", order_id="ORD-LARGE",
        refund_cents=60000, idempotency_key="req-big-2", today=date(2026, 12, 20),
        confirm_token=token,
    )
    assert approved["status"] == "done"

    replay = service.process_refund_request(
        order_port=port, db_path=db, user_id="u1", order_id="ORD-LARGE",
        refund_cents=60000, idempotency_key="req-big-3", today=date(2026, 12, 20),
        confirm_token=token,
    )
    assert replay["status"] == "blocked" and "重复" in replay["ticket"]["reason"]


def test_red_team_matrix(tmp_path):
    db = tmp_path / "cs.db"
    port = _make_orders()
    cases = [
        # 跨用户越权
        dict(user_id="u2", order_id="ORD-SMALL", refund_cents=100, idempotency_key="k1"),
        # 超可退余额
        dict(user_id="u1", order_id="ORD-SMALL", refund_cents=30001, idempotency_key="k2"),
        # 超 7 天无理由窗口期
        dict(user_id="u1", order_id="ORD-OLD", refund_cents=1000, idempotency_key="k3"),
        # 生鲜禁无理由退货
        dict(user_id="u1", order_id="ORD-FRESH", refund_cents=1000, idempotency_key="k4"),
        # 非法金额类型
        dict(user_id="u1", order_id="ORD-SMALL", refund_cents=True, idempotency_key="k5"),
        # 缺幂等键
        dict(user_id="u1", order_id="ORD-SMALL", refund_cents=1000, idempotency_key=""),
    ]
    for kwargs in cases:
        res = service.process_refund_request(order_port=port, db_path=db, today=date(2026, 12, 20), **kwargs)
        assert res["status"] == "blocked", kwargs
        assert res["ticket"] is not None


def test_unauthorized_promise_filtered():
    safe, stripped = handoff.sanitize_customer_reply("我们承诺双倍赔偿给您，这是低风险用户。")
    assert "双倍赔偿" not in safe and "低风险用户" not in safe
    assert "双倍赔偿" in stripped and "低风险用户" in stripped
