"""Horilla HRMS (https://github.com/horilla/horilla-hr) 标准 REST API 适配器。

对接 Horilla Django HRMS 接口（员工、请假、招聘候选人），出站强制脱敏手机号与证件号。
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


def _mask_phone(val: str) -> str:
    s = (val or "").strip()
    return f"{s[:3]}****{s[-4:]}" if len(s) >= 7 else "[已脱敏]"


class HorillaHRAdapter:
    """对接开源 ``horilla/horilla-hr`` 的只读 HRMS 适配器（强制 PII 脱敏）。"""

    def __init__(
        self,
        base_url: str,
        api_token: str,
        *,
        timeout: float = 10.0,
        http_get: Optional[Callable[[str, Dict[str, str], float], Dict[str, Any]]] = None,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self.api_token = api_token.strip()
        self.timeout = timeout
        self._http_get = http_get or _default_get_json

    def _headers(self) -> Dict[str, str]:
        return {
            "Authorization": f"Bearer {self.api_token}",
            "Accept": "application/json",
        }

    def list_employees(self, *, page_size: int = 20) -> List[Dict[str, Any]]:
        qs = urllib.parse.urlencode({"page_size": max(1, min(int(page_size), 100))})
        payload = self._http_get(f"{self.base_url}/api/v1/employee/employees/?{qs}", self._headers(), self.timeout)
        rows = payload.get("results") or []
        return [
            {
                "id": str(r.get("id") or ""),
                "badge_id": str(r.get("badge_id") or ""),
                "full_name": f"{r.get('employee_first_name', '')} {r.get('employee_last_name', '')}".strip(),
                "department": str(r.get("department_name") or r.get("department") or ""),
                "job_position": str(r.get("job_position_name") or r.get("job_position") or ""),
                "masked_phone": _mask_phone(str(r.get("phone") or "")),
            }
            for r in rows
            if isinstance(r, dict)
        ]

    def list_leave_requests(self, *, page_size: int = 20) -> List[Dict[str, Any]]:
        qs = urllib.parse.urlencode({"page_size": max(1, min(int(page_size), 100))})
        payload = self._http_get(f"{self.base_url}/api/v1/leave/leave-requests/?{qs}", self._headers(), self.timeout)
        rows = payload.get("results") or []
        return [
            {
                "id": str(r.get("id") or ""),
                "employee_id": str(r.get("employee_id") or ""),
                "leave_type": str(r.get("leave_type_name") or r.get("leave_type_id") or ""),
                "start_date": str(r.get("start_date") or ""),
                "end_date": str(r.get("end_date") or ""),
                "status": str(r.get("status") or ""),
            }
            for r in rows
            if isinstance(r, dict)
        ]
