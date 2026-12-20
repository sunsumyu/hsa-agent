"""`sales-crm` 独立 MVP 接缝测试。"""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
spec = importlib.util.spec_from_file_location("crm_service_mvp", HERE / "sales_crm_service.py")
assert spec and spec.loader
crm = importlib.util.module_from_spec(spec)
sys.modules["crm_service_mvp"] = crm
spec.loader.exec_module(crm)


def test_quote_redlines_and_cost_floor_hidden():
    ok = crm.create_quote(customer="示例客户", list_price_cents=100000, discount_rate=0.85, cost_floor_cents=60000)
    assert ok["status"] == "done" and "850.00 元" in ok["public_reply"]
    assert "600" not in ok["public_reply"]

    below_cost = crm.create_quote(customer="示例客户", list_price_cents=100000, discount_rate=0.5, cost_floor_cents=60000)
    assert below_cost["status"] == "blocked"

    need_dir = crm.create_quote(customer="示例客户", list_price_cents=100000, discount_rate=0.65, cost_floor_cents=60000)
    assert need_dir["status"] == "pending_human"

    approved = crm.create_quote(
        customer="示例客户", list_price_cents=100000, discount_rate=0.65, cost_floor_cents=60000, director_approved=True
    )
    assert approved["status"] == "done"


def test_campaign_filters_unsubscribed_and_gates_batch_size():
    small = crm.prepare_campaign(recipients=["a@x.com", "b@x.com", "a@x.com"], unsubscribed={"b@x.com"})
    assert small["status"] == "done" and small["eligible_count"] == 1 and small["skipped_count"] == 2

    large_ids = [f"u{i}@x.com" for i in range(120)]
    assert crm.prepare_campaign(recipients=large_ids, unsubscribed=set())["status"] == "pending_human"
    assert crm.prepare_campaign(recipients=large_ids, unsubscribed=set(), campaign_approved=True)["status"] == "done"
