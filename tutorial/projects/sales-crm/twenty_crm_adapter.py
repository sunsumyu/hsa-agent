"""Twenty CRM (https://github.com/twentyhq/twenty) 标准 REST API 适配器。

对接 Twenty 自动生成的 REST API（``/rest/companies``, ``/rest/people``, ``/rest/opportunities``）。
严格零耦合：纯 stdlib HTTP 客户端，仅在显式配置 ``TWENTY_API_URL`` 与 ``TWENTY_API_KEY`` 时启用。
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


class TwentyCRMAdapter:
    """对接开源 ``twentyhq/twenty`` 的只读 CRM 线索与商机适配器。"""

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
            "Authorization": f"Bearer {self.api_key}",
            "Accept": "application/json",
        }

    def list_companies(self, *, limit: int = 20) -> List[Dict[str, Any]]:
        qs = urllib.parse.urlencode({"limit": max(1, min(int(limit), 100))})
        payload = self._http_get(f"{self.base_url}/rest/companies?{qs}", self._headers(), self.timeout)
        rows = (payload.get("data") or {}).get("companies") or payload.get("data") or []
        return [
            {
                "id": str(r.get("id") or ""),
                "name": str(r.get("name") or ""),
                "domain": str(((r.get("domainName") or {}).get("primaryLinkUrl")) or ""),
                "employees": r.get("employees"),
            }
            for r in rows
            if isinstance(r, dict)
        ]

    def list_opportunities(self, *, limit: int = 20) -> List[Dict[str, Any]]:
        qs = urllib.parse.urlencode({"limit": max(1, min(int(limit), 100))})
        payload = self._http_get(f"{self.base_url}/rest/opportunities?{qs}", self._headers(), self.timeout)
        rows = (payload.get("data") or {}).get("opportunities") or payload.get("data") or []
        result: List[Dict[str, Any]] = []
        for r in rows:
            if not isinstance(r, dict):
                continue
            amount = r.get("amount") or {}
            # Twenty stores amountMicros (1 unit = 1e6 micros)
            micros = amount.get("amountMicros")
            result.append(
                {
                    "id": str(r.get("id") or ""),
                    "name": str(r.get("name") or ""),
                    "stage": str(r.get("stage") or ""),
                    "amount_yuan": round(float(micros) / 1_000_000, 2) if micros is not None else None,
                    "currency": str(amount.get("currencyCode") or "CNY"),
                    "close_date": str(r.get("closeDate") or ""),
                }
            )
        return result
