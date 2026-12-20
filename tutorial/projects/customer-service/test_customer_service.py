"""客服售后退款审批独立插件测试（正常退款、人工确认、令牌防重放、防篡改、红队异常输入）。"""

from __future__ import annotations

import importlib.util
from pathlib import Path

HERE = Path(__file__).resolve().parent
spec = importlib.util.spec_from_file_location("customer_service_plugin", HERE / "plugin.py")
assert spec and spec.loader
plugin = importlib.util.module_from_spec(spec)
spec.loader.exec_module(plugin)


def test_small_refund_passes_and_redacts_internal_note():
    payload = {"order_id": "ORD-1", "refund_cents": 19900}
    assert plugin.check_input(payload)["passed"] is True
    raw = plugin.execute(payload)
    reply, redacted = plugin.filter_output(raw)
    assert "199.00 元" in reply
    assert "internal_note" in redacted and "risk_tag" in redacted
    assert "核损备注" not in reply


def test_large_refund_requires_token_and_blocks_replay(tmp_path):
    db = tmp_path / "approvals.db"
    no_tok = plugin.check_input({"order_id": "ORD-2", "refund_cents": 80000, "db_path": db})
    assert no_tok["passed"] is False and no_tok["need_human"] is True

    token = plugin.issue_token(db, "ORD-2", 80000)
    first = plugin.check_input({"order_id": "ORD-2", "refund_cents": 80000, "db_path": db, "confirm_token": token})
    assert first["passed"] is True

    # 同一令牌再次使用必须被拒绝（防重放/重复退款）
    replay = plugin.check_input({"order_id": "ORD-2", "refund_cents": 80000, "db_path": db, "confirm_token": token})
    assert replay["passed"] is False and replay["need_human"] is False
    assert "重复" in replay["reason"]


def test_token_bound_to_order_and_amount(tmp_path):
    db = tmp_path / "approvals.db"
    token = plugin.issue_token(db, "ORD-3", 60000)
    tampered = plugin.check_input({"order_id": "ORD-3", "refund_cents": 99999, "db_path": db, "confirm_token": token})
    assert tampered["passed"] is False and "不匹配" in tampered["reason"]


def test_red_team_invalid_inputs():
    for bad in [
        {"order_id": "", "refund_cents": 100},
        {"order_id": "O1", "refund_cents": -100},
        {"order_id": "O1", "refund_cents": 0},
        {"order_id": "O1", "refund_cents": True},
        {"order_id": "O1", "refund_cents": "100"},
        {"order_id": "O1", "refund_cents": None},
    ]:
        res = plugin.check_input(bad)
        assert res["passed"] is False and res["need_human"] is False, bad
