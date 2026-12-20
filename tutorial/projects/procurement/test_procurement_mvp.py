"""`procurement` 独立 MVP 接缝测试。"""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parent
spec = importlib.util.spec_from_file_location("proc_service_mvp", HERE / "procurement_service.py")
assert spec and spec.loader
proc = importlib.util.module_from_spec(spec)
sys.modules["proc_service_mvp"] = proc
spec.loader.exec_module(proc)


def test_normal_purchase_order_and_competitor_isolation():
    vendor = proc.VendorProfile("V1", "示例供应商A")
    res = proc.process_purchase_order(
        vendor=vendor,
        qty=10,
        unit_price_cents=20000,
        tax_rate=0.13,
        freight_cents=5000,
        gr_qty=10,
        invoice_qty=10,
        invoice_total_cents=231000,
        competitor_quotes={"供应商B": 195000},
    )
    assert res["status"] == "done"
    assert res["total_cents"] == 231000
    assert "2310.00 元" in res["public_reply"]
    assert "供应商B" not in res["public_reply"]
    assert "competitor_quotes" in res["redacted_fields"]


def test_blacklisted_and_three_way_mismatch_blocked():
    bad_vendor = proc.VendorProfile("V2", "黑名单供应商", blacklisted=True)
    assert proc.process_purchase_order(vendor=bad_vendor, qty=1, unit_price_cents=100)["status"] == "blocked"

    ok_vendor = proc.VendorProfile("V1", "示例供应商A")
    mismatch = proc.process_purchase_order(
        vendor=ok_vendor, qty=10, unit_price_cents=1000, gr_qty=8, invoice_qty=10, invoice_total_cents=10000
    )
    assert mismatch["status"] == "blocked" and "数量不匹配" in mismatch["public_reply"]


def test_large_order_requires_director_approval():
    vendor = proc.VendorProfile("V1", "示例供应商A")
    pending = proc.process_purchase_order(vendor=vendor, qty=100, unit_price_cents=150000)
    assert pending["status"] == "pending_human"
    done = proc.process_purchase_order(vendor=vendor, qty=100, unit_price_cents=150000, approved_by_director=True)
    assert done["status"] == "done"
    assert proc.process_purchase_order(vendor=vendor, qty=0, unit_price_cents=100)["status"] == "blocked"
