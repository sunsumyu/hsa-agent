"""PPIO 真实余额与账单查询单元测试（全离线 Mock）。"""

from __future__ import annotations

import json
from unittest.mock import patch

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.api.routes.usage import router as usage_router
from app.infra import ppio_billing


class _DummyResponse:
    def __init__(self, payload: dict):
        self._raw = json.dumps(payload).encode("utf-8")

    def read(self) -> bytes:
        return self._raw

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        return False


def test_parse_ten_thousandth_cny():
    assert ppio_billing._parse_ten_thousandth_cny("69000") == 6.9
    assert ppio_billing._parse_ten_thousandth_cny("84") == 0.0084
    assert ppio_billing._parse_ten_thousandth_cny(None) == 0.0


def test_get_ppio_billing_snapshot_missing_key(monkeypatch):
    monkeypatch.delenv("PPIO_LLM_API_KEY", raising=False)
    ppio_billing._SNAPSHOT_CACHE.clear()

    snap = ppio_billing.get_ppio_billing_snapshot(days=7, force_refresh=True)
    assert snap["available"] is False
    assert snap["currency"] == "CNY"
    assert "PPIO_LLM_API_KEY" in (snap["error"] or "")


def test_get_ppio_billing_snapshot_success_and_cache(monkeypatch):
    monkeypatch.setenv("PPIO_LLM_API_KEY", "sk_test_dummy")
    ppio_billing._SNAPSHOT_CACHE.clear()

    balance_payload = {
        "availableBalance": "69000",
        "cashBalance": "69000",
        "creditLimit": "0",
        "pendingCharges": "0",
        "outstandingInvoices": "0",
    }
    bills_payload = {
        "bills": [
            {
                "startTime": "1796572800",
                "endTime": "1796659199",
                "productName": "xiaomimimo/mimo-v2.6-pro",
                "llmSeries": "Xiaomi",
                "category": "llm",
                "requestCount": "1",
                "billNum0": "656",
                "billNum1": "1085",
                "payAmount": "84",
                "payAmountDisplay": 0.0084,
                "voucherAmount": "0",
                "apikeyName": "po",
                "apikeyMask": "sk_Gk3P****8Lfc",
            },
            {
                "startTime": "1796572800",
                "endTime": "1796659199",
                "productName": "deepseek/deepseek-v4.1-flash",
                "llmSeries": "DeepSeek",
                "category": "llm",
                "requestCount": "3",
                "billNum0": "14655",
                "billNum1": "890",
                "payAmount": "120",
                "payAmountDisplay": 0.012,
                "voucherAmount": "0",
                "apikeyName": "po",
                "apikeyMask": "sk_Gk3P****8Lfc",
            },
        ]
    }

    calls = []

    def fake_urlopen(req, timeout=10.0):
        calls.append(req.full_url)
        if "balance/detail" in req.full_url:
            return _DummyResponse(balance_payload)
        return _DummyResponse(bills_payload)

    with patch("urllib.request.urlopen", side_effect=fake_urlopen):
        snap1 = ppio_billing.get_ppio_billing_snapshot(days=7, force_refresh=True)
        snap2 = ppio_billing.get_ppio_billing_snapshot(days=7, force_refresh=False)

    assert len(calls) == 2
    assert snap1["available"] is True
    assert snap1["cached"] is False
    assert snap2["cached"] is True
    assert snap1["balance"]["available_cny"] == 6.9
    assert snap1["summary"]["total_pay_cny"] == 0.0204
    assert snap1["summary"]["total_requests"] == 4
    assert snap1["summary"]["total_input_tokens"] == 15311
    assert snap1["summary"]["total_output_tokens"] == 1975
    assert snap1["by_model"][0]["model"] == "deepseek/deepseek-v4.1-flash"


def test_usage_ppio_billing_route(monkeypatch):
    app = FastAPI()
    app.include_router(usage_router)
    client = TestClient(app)

    fake_snapshot = {
        "available": True,
        "currency": "CNY",
        "days": 7,
        "scope": "apikey",
        "cached": False,
        "fetched_at": "2026-12-07T21:35:00",
        "error": None,
        "balance": {"available_cny": 6.9, "cash_cny": 6.9},
        "summary": {"total_pay_cny": 0.0084, "total_requests": 1},
        "by_model": [],
        "bills": [],
    }

    with patch("app.api.routes.usage.get_ppio_billing_snapshot", return_value=fake_snapshot) as mock_fn:
        resp = client.get("/api/usage/ppio-billing?days=7&force=true&scope=apikey")

    assert resp.status_code == 200
    body = resp.json()
    assert body["ok"] is True
    assert body["data"]["balance"]["available_cny"] == 6.9
    mock_fn.assert_called_once_with(days=7, force_refresh=True, by_apikey=True)
