"""
app/infra/ppio_billing.py
=========================
PPIO（派欧云）真实余额与账单查询客户端。

通过 PPIO 官方管理 API（https://api.ppio.com）只读拉取：
1. 账户余额明细：/openapi/v1/billing/balance/detail（返回单位为 1/10000 元，自动换算为人民币元）
2. API Key / 账户账单列表：/openapi/v1/billing/apikey/bill/list 与 /openapi/v1/billing/bill/list
"""

from __future__ import annotations

import json
import os
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from threading import Lock
from typing import Any, Dict, List, Optional, Tuple

from loguru import logger

PPIO_BILLING_BASE_URL = "https://api.ppio.com"
_CACHE_TTL_SECONDS = 60.0
_CACHE_LOCK = Lock()
_SNAPSHOT_CACHE: Dict[Tuple[int, bool], Tuple[float, Dict[str, Any]]] = {}


def _resolve_api_key(api_key: Optional[str] = None) -> str:
    """获取 PPIO API Key，优先使用显式入参，其次读取环境变量。"""
    if api_key is not None:
        return api_key.strip()
    return (os.getenv("PPIO_LLM_API_KEY") or "").strip()


def _parse_int(value: Any, default: int = 0) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def _parse_float(value: Any, default: float = 0.0) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


def _parse_ten_thousandth_cny(raw: Any) -> float:
    """PPIO 金额高精度字段以 1/10000 元（0.0001 元）表示，换算为标准人民币元。"""
    return round(_parse_float(raw, 0.0) / 10000.0, 4)


def _ppio_get_json(path: str, api_key: str, query: Optional[Dict[str, Any]] = None, timeout: float = 10.0) -> Dict[str, Any]:
    """发起 PPIO 管理 API 只读 GET 请求并解析 JSON。"""
    url = f"{PPIO_BILLING_BASE_URL}{path}"
    if query:
        url = f"{url}?{urllib.parse.urlencode(query)}"
    req = urllib.request.Request(
        url,
        headers={
            "Authorization": f"Bearer {api_key}",
            "Accept": "application/json",
            "User-Agent": "Argus-Agent/1.0",
        },
        method="GET",
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            payload = resp.read().decode("utf-8")
            return json.loads(payload) if payload else {}
    except urllib.error.HTTPError as exc:
        body = ""
        try:
            body = exc.read().decode("utf-8", errors="ignore")
        except Exception:
            body = ""
        raise RuntimeError(f"PPIO HTTP {exc.code}: {body[:200] or exc.reason}") from exc
    except urllib.error.URLError as exc:
        raise RuntimeError(f"PPIO 网络请求失败: {exc.reason}") from exc


def fetch_ppio_balance(api_key: Optional[str] = None, timeout: float = 8.0) -> Dict[str, Any]:
    """查询 PPIO 账户余额明细，换算为人民币元。"""
    key = _resolve_api_key(api_key)
    if not key:
        raise ValueError("未配置 PPIO_LLM_API_KEY")

    data = _ppio_get_json("/openapi/v1/billing/balance/detail", key, timeout=timeout)
    return {
        "currency": "CNY",
        "available_cny": _parse_ten_thousandth_cny(data.get("availableBalance")),
        "cash_cny": _parse_ten_thousandth_cny(data.get("cashBalance")),
        "credit_limit_cny": _parse_ten_thousandth_cny(data.get("creditLimit")),
        "pending_charges_cny": _parse_ten_thousandth_cny(data.get("pendingCharges")),
        "outstanding_invoices_cny": _parse_ten_thousandth_cny(data.get("outstandingInvoices")),
        "raw": data,
    }


def _normalize_bill_item(item: Dict[str, Any]) -> Dict[str, Any]:
    pay_cny = item.get("payAmountDisplay")
    if pay_cny is None:
        pay_cny = _parse_ten_thousandth_cny(item.get("payAmount"))
    else:
        pay_cny = round(_parse_float(pay_cny, 0.0), 4)

    start_ts = _parse_int(item.get("startTime"))
    end_ts = _parse_int(item.get("endTime"))
    date_label = ""
    if start_ts > 0:
        date_label = datetime.fromtimestamp(start_ts, tz=timezone.utc).astimezone().strftime("%Y-%m-%d")

    return {
        "date": date_label,
        "start_time": start_ts,
        "end_time": end_ts,
        "model": item.get("productName") or "unknown",
        "series": item.get("llmSeries") or "",
        "category": item.get("category") or "",
        "requests": _parse_int(item.get("requestCount")),
        "input_tokens": _parse_int(item.get("billNum0")),
        "output_tokens": _parse_int(item.get("billNum1")),
        "pay_cny": pay_cny,
        "voucher_cny": _parse_ten_thousandth_cny(item.get("voucherAmount")),
        "apikey_name": item.get("apikeyName") or "",
        "apikey_mask": item.get("apikeyMask") or "",
    }


def _aggregate_bills(bills: List[Dict[str, Any]]) -> Tuple[Dict[str, Any], List[Dict[str, Any]]]:
    total_pay = 0.0
    total_voucher = 0.0
    total_requests = 0
    total_input = 0
    total_output = 0
    model_buckets: Dict[str, Dict[str, Any]] = {}

    for bill in bills:
        total_pay += bill["pay_cny"]
        total_voucher += bill["voucher_cny"]
        total_requests += bill["requests"]
        total_input += bill["input_tokens"]
        total_output += bill["output_tokens"]

        model = bill["model"]
        bucket = model_buckets.setdefault(
            model,
            {
                "model": model,
                "series": bill["series"],
                "requests": 0,
                "input_tokens": 0,
                "output_tokens": 0,
                "pay_cny": 0.0,
            },
        )
        bucket["requests"] += bill["requests"]
        bucket["input_tokens"] += bill["input_tokens"]
        bucket["output_tokens"] += bill["output_tokens"]
        bucket["pay_cny"] = round(bucket["pay_cny"] + bill["pay_cny"], 4)

    summary = {
        "currency": "CNY",
        "total_pay_cny": round(total_pay, 4),
        "total_voucher_cny": round(total_voucher, 4),
        "total_requests": total_requests,
        "total_input_tokens": total_input,
        "total_output_tokens": total_output,
        "total_tokens": total_input + total_output,
    }
    by_model = sorted(model_buckets.values(), key=lambda x: (-x["pay_cny"], -x["requests"], x["model"]))
    return summary, by_model


def fetch_ppio_bills(
    days: int = 7,
    cycle_type: str = "Day",
    product_category: str = "llm",
    by_apikey: bool = True,
    api_key: Optional[str] = None,
    timeout: float = 10.0,
) -> Dict[str, Any]:
    """查询指定天数内的 PPIO 实际账单列表并汇总。"""
    key = _resolve_api_key(api_key)
    if not key:
        raise ValueError("未配置 PPIO_LLM_API_KEY")

    safe_days = max(1, min(int(days), 90))
    end_ts = int(time.time())
    start_ts = end_ts - safe_days * 86400

    path = "/openapi/v1/billing/apikey/bill/list" if by_apikey else "/openapi/v1/billing/bill/list"
    query: Dict[str, Any] = {
        "cycleType": cycle_type,
        "startTime": start_ts,
        "endTime": end_ts,
    }
    if not by_apikey and product_category:
        query["productCategory"] = product_category

    data = _ppio_get_json(path, key, query=query, timeout=timeout)
    raw_bills = data.get("bills") or []
    normalized = [_normalize_bill_item(item) for item in raw_bills]
    normalized.sort(key=lambda x: (-x["start_time"], -x["pay_cny"], x["model"]))
    summary, by_model = _aggregate_bills(normalized)
    return {
        "days": safe_days,
        "scope": "apikey" if by_apikey else "account",
        "summary": summary,
        "by_model": by_model,
        "bills": normalized,
    }


def get_ppio_billing_snapshot(
    days: int = 7,
    force_refresh: bool = False,
    by_apikey: bool = True,
    api_key: Optional[str] = None,
) -> Dict[str, Any]:
    """
    获取 PPIO 真实余额与近期实际账单快照（带 60 秒内存缓存与异常降级）。
    """
    safe_days = max(1, min(int(days), 90))
    cache_key = (safe_days, by_apikey)
    now = time.monotonic()

    if not force_refresh and api_key is None:
        with _CACHE_LOCK:
            cached = _SNAPSHOT_CACHE.get(cache_key)
            if cached and (now - cached[0]) < _CACHE_TTL_SECONDS:
                return {**cached[1], "cached": True}

    key = _resolve_api_key(api_key)
    if not key:
        return {
            "available": False,
            "currency": "CNY",
            "days": safe_days,
            "cached": False,
            "fetched_at": datetime.now().isoformat(),
            "error": "未配置 PPIO_LLM_API_KEY",
            "balance": None,
            "summary": None,
            "by_model": [],
            "bills": [],
        }

    try:
        balance = fetch_ppio_balance(api_key=key)
        bill_data = fetch_ppio_bills(days=safe_days, by_apikey=by_apikey, api_key=key)
        snapshot = {
            "available": True,
            "currency": "CNY",
            "days": safe_days,
            "scope": bill_data["scope"],
            "cached": False,
            "fetched_at": datetime.now().isoformat(),
            "error": None,
            "balance": {k: v for k, v in balance.items() if k != "raw"},
            "summary": bill_data["summary"],
            "by_model": bill_data["by_model"],
            "bills": bill_data["bills"],
        }
        if api_key is None:
            with _CACHE_LOCK:
                _SNAPSHOT_CACHE[cache_key] = (now, snapshot)
        return snapshot
    except Exception as exc:
        logger.warning(f"PPIO 实际账单查询失败: {exc}")
        return {
            "available": False,
            "currency": "CNY",
            "days": safe_days,
            "scope": "apikey" if by_apikey else "account",
            "cached": False,
            "fetched_at": datetime.now().isoformat(),
            "error": str(exc),
            "balance": None,
            "summary": None,
            "by_model": [],
            "bills": [],
        }
