"""Medusa (https://github.com/medusajs/medusa) Admin REST API 适配器。

对接 Medusa 开源无头电商后端（``/admin/products``），作为电商内容合规审核的权威 PIM 价格源。
"""

from __future__ import annotations

import json
import urllib.parse
import urllib.request
from typing import Any, Callable, Dict, List, Optional


def _default_get_json(url: str, headers: Dict[str, str], timeout: float) -> Dict[str, Any]:
    req = urllib.request.Request(url, headers=headers, method="GET")
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8"))


class MedusaPIMAdapter:
    """对接开源 ``medusajs/medusa`` 的只读商品目录与标价适配器。"""

    def __init__(
        self,
        base_url: str,
        api_key: str,
        *,
        timeout: float = 10.0,
        http_get: Optional[Callable[[str, Dict[str, str], float], Dict[str, Any]]] = None,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self.api_key = api_key.strip()
        self.timeout = timeout
        self._http_get = http_get or _default_get_json

    def _headers(self) -> Dict[str, str]:
        return {
            "x-medusa-access-token": self.api_key,
            "Accept": "application/json",
        }

    def list_products(self, *, limit: int = 20) -> List[Dict[str, Any]]:
        qs = urllib.parse.urlencode({"limit": max(1, min(int(limit), 100))})
        payload = self._http_get(f"{self.base_url}/admin/products?{qs}", self._headers(), self.timeout)
        rows = payload.get("products") or []
        items: List[Dict[str, Any]] = []
        for p in rows:
            if not isinstance(p, dict):
                continue
            variants = p.get("variants") or []
            first_price = None
            first_sku = ""
            if variants and isinstance(variants[0], dict):
                first_sku = str(variants[0].get("sku") or "")
                prices = variants[0].get("prices") or []
                if prices and isinstance(prices[0], dict) and prices[0].get("amount") is not None:
                    first_price = float(prices[0]["amount"]) / 100.0
            items.append(
                {
                    "id": str(p.get("id") or ""),
                    "title": str(p.get("title") or ""),
                    "status": str(p.get("status") or ""),
                    "sku": first_sku,
                    "price_yuan": first_price,
                }
            )
        return items
