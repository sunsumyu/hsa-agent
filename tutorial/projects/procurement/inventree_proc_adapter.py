"""InvenTree (https://github.com/inventree/InvenTree) 标准 REST API 适配器。

对接 InvenTree 开源采购与库存管理系统（供应商 ``/api/company/?is_supplier=true``、采购单 ``/api/order/po/``）。
"""

from __future__ import annotations

import json
import urllib.parse
import urllib.request
from typing import Any, Callable, Dict, List, Optional


def _default_get_json(url: str, headers: Dict[str, str], timeout: float) -> Any:
    req = urllib.request.Request(url, headers=headers, method="GET")
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8"))


class InvenTreeProcurementAdapter:
    """对接开源 ``inventree/InvenTree`` 的只读供应商与采购单（PO）适配器。"""

    def __init__(
        self,
        base_url: str,
        api_token: str,
        *,
        timeout: float = 10.0,
        http_get: Optional[Callable[[str, Dict[str, str], float], Any]] = None,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self.api_token = api_token.strip()
        self.timeout = timeout
        self._http_get = http_get or _default_get_json

    def _headers(self) -> Dict[str, str]:
        return {
            "Authorization": f"Token {self.api_token}",
            "Accept": "application/json",
        }

    def list_suppliers(self, *, limit: int = 20) -> List[Dict[str, Any]]:
        qs = urllib.parse.urlencode({"is_supplier": "true", "limit": max(1, min(int(limit), 100))})
        payload = self._http_get(f"{self.base_url}/api/company/?{qs}", self._headers(), self.timeout)
        rows = payload.get("results") if isinstance(payload, dict) else (payload or [])
        return [
            {
                "pk": r.get("pk"),
                "name": str(r.get("name") or ""),
                "active": bool(r.get("active", True)),
                "currency": str(r.get("currency") or "CNY"),
            }
            for r in rows
            if isinstance(r, dict)
        ]

    def list_purchase_orders(self, *, limit: int = 20) -> List[Dict[str, Any]]:
        qs = urllib.parse.urlencode({"limit": max(1, min(int(limit), 100))})
        payload = self._http_get(f"{self.base_url}/api/order/po/?{qs}", self._headers(), self.timeout)
        rows = payload.get("results") if isinstance(payload, dict) else (payload or [])
        return [
            {
                "pk": r.get("pk"),
                "reference": str(r.get("reference") or ""),
                "supplier": r.get("supplier"),
                "status_text": str(r.get("status_text") or r.get("status") or ""),
                "total_price": r.get("total_price"),
                "total_price_currency": str(r.get("total_price_currency") or "CNY"),
            }
            for r in rows
            if isinstance(r, dict)
        ]
