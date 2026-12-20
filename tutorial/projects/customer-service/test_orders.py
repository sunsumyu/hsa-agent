"""`cs-01` 订单与物流只读适配器测试。"""

from __future__ import annotations

import importlib.util
import sys
from datetime import date
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parent
spec = importlib.util.spec_from_file_location("cs_orders", HERE / "orders.py")
assert spec and spec.loader
orders = importlib.util.module_from_spec(spec)
sys.modules["cs_orders"] = orders
spec.loader.exec_module(orders)


def _sample_adapter():
    return orders.FakeOrderAdapter(
        {
            "ORD-100": orders.OrderRecord(
                order_id="ORD-100",
                user_id="user-a",
                status="delivered",
                category="standard",
                paid_cents=80000,
                refunded_cents=20000,
                delivered_on=date(2026, 12, 15),
                logistics_note="已签收",
            )
        }
    )


def test_get_order_for_owner_returns_refundable_balance():
    rec = _sample_adapter().get_order_for_user("ORD-100", "user-a")
    assert rec.refundable_cents == 60000
    assert rec.logistics_note == "已签收"


def test_get_order_blocks_cross_user_access():
    with pytest.raises(PermissionError):
        _sample_adapter().get_order_for_user("ORD-100", "user-b")


def test_get_order_missing_raises_lookup_error():
    with pytest.raises(LookupError):
        _sample_adapter().get_order_for_user("ORD-404", "user-a")


def test_get_order_rejects_blank_identity():
    with pytest.raises(PermissionError):
        _sample_adapter().get_order_for_user("ORD-100", "")
