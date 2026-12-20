"""Keep AIOps (https://github.com/keephq/keep) REST API 告警拉取与脱敏适配器。

对接 Keep 开源 AIOps 告警管理平台（``/alerts``），并对告警描述中的 API Key / Token / 密码做强制脱敏。
"""

from __future__ import annotations

import json
import re
import urllib.parse
import urllib.request
from typing import Any, Callable, Dict, List, Optional

_SECRET_PATTERNS = (
    re.compile(r"(sk-[A-Za-z0-9_\-]{8,})"),
    re.compile(r"((?:token|password|api_key|secret)\s*[:=]\s*)\S+", re.IGNORECASE),
    re.compile(r"(Bearer\s+)[A-Za-z0-9._\-]{8,}", re.IGNORECASE),
)


def _scrub(text: str) -> str:
    cleaned = _SECRET_PATTERNS[0].sub("[KEY已脱敏]", text or "")
    cleaned = _SECRET_PATTERNS[1].sub(r"\1[已脱敏]", cleaned)
    return _SECRET_PATTERNS[2].sub(r"\1[已脱敏]", cleaned)


def _default_get_json(url: str, headers: Dict[str, str], timeout: float) -> Any:
    req = urllib.request.Request(url, headers=headers, method="GET")
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8"))


class KeepAIOpsAdapter:
    """对接开源 ``keephq/keep`` 的只读告警与事件分派适配器。"""

    def __init__(
        self,
        base_url: str,
        api_key: str,
        *,
        timeout: float = 10.0,
        http_get: Optional[Callable[[str, Dict[str, str], float], Any]] = None,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self.api_key = api_key.strip()
        self.timeout = timeout
        self._http_get = http_get or _default_get_json

    def _headers(self) -> Dict[str, str]:
        return {
            "X-API-KEY": self.api_key,
            "Accept": "application/json",
        }

    def list_alerts(self, *, limit: int = 20) -> List[Dict[str, Any]]:
        qs = urllib.parse.urlencode({"limit": max(1, min(int(limit), 100))})
        payload = self._http_get(f"{self.base_url}/alerts?{qs}", self._headers(), self.timeout)
        rows = payload if isinstance(payload, list) else (payload.get("alerts") or payload.get("results") or [])
        return [
            {
                "id": str(r.get("id") or r.get("fingerprint") or ""),
                "name": str(r.get("name") or ""),
                "severity": str(r.get("severity") or ""),
                "status": str(r.get("status") or ""),
                "source": r.get("source") or [],
                "description": _scrub(str(r.get("description") or "")),
            }
            for r in rows
            if isinstance(r, dict)
        ]
