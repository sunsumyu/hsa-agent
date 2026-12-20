"""Prometheus 真实只读监控适配器（供研发与 IT 运维 Agent 查询实时 Targets 与 Alerts）。

严格零耦合：纯 stdlib ``urllib.request``，零新增依赖，零修改 ``app/`` 或 ``cores/``。
默认对接本机 Prometheus（``PROMETHEUS_URL``，例如 ``http://127.0.0.1:9090``）。
"""

from __future__ import annotations

import json
import urllib.request
from typing import Any, Callable, Dict, List, Optional


def _default_get_json(url: str, timeout: float) -> Dict[str, Any]:
    req = urllib.request.Request(url, headers={"Accept": "application/json"}, method="GET")
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8"))


class PrometheusOpsAdapter:
    """对接真实 Prometheus HTTP API v1（``/api/v1/targets``, ``/api/v1/alerts``）的只读适配器。"""

    def __init__(
        self,
        base_url: str,
        *,
        timeout: float = 5.0,
        http_get: Optional[Callable[[str, float], Dict[str, Any]]] = None,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self.timeout = timeout
        self._http_get = http_get or _default_get_json

    def list_targets(self) -> Dict[str, Any]:
        payload = self._http_get(f"{self.base_url}/api/v1/targets", self.timeout)
        active = ((payload.get("data") or {}).get("activeTargets")) or []
        targets: List[Dict[str, Any]] = []
        down_count = 0
        for t in active:
            health = str(t.get("health") or "unknown")
            if health != "up":
                down_count += 1
            labels = t.get("labels") or {}
            targets.append(
                {
                    "job": str(labels.get("job") or ""),
                    "instance": str(labels.get("instance") or ""),
                    "health": health,
                    "last_error": str(t.get("lastError") or ""),
                }
            )
        return {
            "status": "pending_human" if down_count > 0 else "done",
            "total": len(targets),
            "up_count": len(targets) - down_count,
            "down_count": down_count,
            "targets": targets,
            "public_reply": (
                f"Prometheus 实时巡检：共 {len(targets)} 个采集目标，"
                f"健康 {len(targets) - down_count} 个，异常 {down_count} 个。"
            ),
        }

    def list_alerts(self) -> Dict[str, Any]:
        payload = self._http_get(f"{self.base_url}/api/v1/alerts", self.timeout)
        raw_alerts = ((payload.get("data") or {}).get("alerts")) or []
        alerts: List[Dict[str, Any]] = []
        for a in raw_alerts:
            labels = a.get("labels") or {}
            ann = a.get("annotations") or {}
            alerts.append(
                {
                    "alertname": str(labels.get("alertname") or ""),
                    "severity": str(labels.get("severity") or ""),
                    "state": str(a.get("state") or ""),
                    "instance": str(labels.get("instance") or ""),
                    "summary": str(ann.get("summary") or ann.get("description") or ""),
                }
            )
        return {
            "status": "pending_human" if alerts else "done",
            "count": len(alerts),
            "alerts": alerts,
            "public_reply": f"Prometheus 当前活跃告警共 {len(alerts)} 条。",
        }
