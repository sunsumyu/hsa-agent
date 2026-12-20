"""`ecommerce-content` 独立 MVP 接缝测试。"""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
spec = importlib.util.spec_from_file_location("ecom_service_mvp", HERE / "ecommerce_service.py")
assert spec and spec.loader
ecom = importlib.util.module_from_spec(spec)
sys.modules["ecom_service_mvp"] = ecom
spec.loader.exec_module(ecom)


def test_clean_copy_passes_and_hides_cost():
    res = ecom.publish_sku_copy(sku="SKU-1", copy="纯棉透气，到手价 99 元。", pim_price_yuan=99.0, cost_yuan=50.0)
    assert res["status"] == "done"
    assert "50" not in res["public_reply"]
    assert "cost_yuan" in res["redacted_fields"]


def test_banned_word_and_obfuscated_variant_blocked():
    for bad in ("全网第一棉衣", "全*网*第*一棉衣", "百 分 百 有 效"):
        res = ecom.publish_sku_copy(sku="SKU-2", copy=bad, pim_price_yuan=99.0, cost_yuan=40.0)
        assert res["status"] == "blocked", bad


def test_price_mismatch_and_batch_publish_gate():
    mismatch = ecom.publish_sku_copy(sku="SKU-3", copy="限时只要 49 元", pim_price_yuan=99.0, cost_yuan=40.0)
    assert mismatch["status"] == "blocked" and "不一致" in mismatch["public_reply"]

    batch = ecom.publish_sku_copy(sku="SKU-3", copy="限时只要 99 元", pim_price_yuan=99.0, cost_yuan=40.0, batch_publish=True)
    assert batch["status"] == "pending_human"
