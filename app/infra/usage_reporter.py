"""
app/infra/usage_reporter.py
===========================
算力治理与实时指标报表构建器（从 UsageTracker 拆分，保持单文件职责清晰）。
"""

from __future__ import annotations

import time
from datetime import datetime
from typing import Any, Callable, Dict


def build_governance_snapshot(
    *,
    today: str,
    model_configs: Dict[str, Any],
    usage_snapshot: Dict[str, int],
    requests_snapshot: Dict[str, int],
    total_snapshot: Dict[str, int],
    blacklist_snapshot: Dict[str, float],
    routing_observability: Dict[str, Any],
    infer_provider: Callable[[str, str], str],
    get_stability_score: Callable[[str], float],
    get_avg_latency: Callable[[str], float],
    get_burnout_prediction: Callable[[str], int],
) -> Dict[str, Any]:
    """根据已加锁拷贝的快照数据构建治理报表。"""
    nodes = []
    total_tokens = 0
    total_cost = 0.0
    now = time.time()

    for model_id, cfg in model_configs.items():
        daily_tokens = usage_snapshot.get(model_id, 0)
        daily_requests = requests_snapshot.get(model_id, 0)
        total_tokens_all = total_snapshot.get(model_id, 0)
        stability = get_stability_score(model_id)
        avg_latency = get_avg_latency(model_id)

        i_tokens = int(daily_tokens * 0.6)
        o_tokens = daily_tokens - i_tokens
        cost = (i_tokens / 1000) * cfg.input_cost_1k + (o_tokens / 1000) * cfg.output_cost_1k

        is_blacklisted = not cfg.is_active or (
            model_id in blacklist_snapshot and now < blacklist_snapshot.get(model_id, 0)
        )
        status = "BLACKLISTED" if is_blacklisted else ("ACTIVE" if daily_requests > 0 else "STANDBY")

        nodes.append({
            "id": model_id,
            "provider": infer_provider(model_id, getattr(cfg, "api_key_env", "")),
            "tier": cfg.priority if hasattr(cfg, "priority") else 1,
            "weight": getattr(cfg, "weight", 100),
            "status": status,
            "daily_tokens": daily_tokens,
            "daily_requests": daily_requests,
            "total_tokens": total_tokens_all,
            "daily_quota": cfg.daily_quota,
            "quota_pct": round(daily_tokens / cfg.daily_quota * 100, 1) if cfg.daily_quota else 0,
            "cost_usd": round(cost, 4),
            "stability": round(stability * 100),
            "avg_latency_ms": round(avg_latency),
            "burnout_rounds": get_burnout_prediction(model_id),
            "last_error": cfg.last_error,
        })
        total_tokens += daily_tokens
        total_cost += cost

    nodes.sort(key=lambda x: x["daily_tokens"], reverse=True)
    return {
        "timestamp": datetime.now().isoformat(),
        "today": today,
        "total_daily_tokens": total_tokens,
        "total_daily_cost_usd": round(total_cost, 4),
        "active_nodes": sum(1 for n in nodes if n["status"] == "ACTIVE"),
        "blacklisted_nodes": sum(1 for n in nodes if n["status"] == "BLACKLISTED"),
        "nodes": nodes,
        "routing_observability": routing_observability,
    }


def build_realtime_metrics(
    *,
    today: str,
    current_min: str,
    model_configs: Dict[str, Any],
    daily: Dict[str, int],
    total: Dict[str, int],
    requests_snapshot: Dict[str, int],
    cloud_remaining_tokens: Dict[str, int],
    get_rpm: Callable[[str, str], int],
    get_tpm: Callable[[str, str], int],
) -> Dict[str, Any]:
    """根据已加锁拷贝的快照数据构建实时 Token 与成本细分报表。"""
    models_detail = []
    for model_id, cfg in model_configs.items():
        current = daily.get(model_id, 0)
        rpd = requests_snapshot.get(model_id, 0)
        rpm = get_rpm(model_id, current_min)
        tpm = get_tpm(model_id, current_min)
        quota = cfg.daily_quota
        est_cost = (current / 1000) * (cfg.input_cost_1k * 0.75 + cfg.output_cost_1k * 0.25)

        models_detail.append({
            "id": model_id,
            "name": cfg.model_name,
            "provider": cfg.provider,
            "daily_used": current,
            "daily_quota": quota,
            "daily_requests": rpd,
            "rpd_limit": cfg.rpd_limit,
            "current_rpm": rpm,
            "rpm_limit": cfg.rpm_limit,
            "current_tpm": tpm,
            "tpm_limit": cfg.tpm_limit,
            "usage_pct": round(current / max(quota, 1) * 100, 1),
            "estimated_cost": round(est_cost, 4),
            "lifetime_tokens": total.get(model_id, 0),
            "remaining_tokens": cloud_remaining_tokens.get(model_id),
        })

    return {
        "date": today,
        "current_minute": current_min,
        "models": models_detail,
        "total_daily_tokens": sum(daily.values()),
        "total_lifetime_tokens": sum(total.values()),
        "total_daily_requests": sum(requests_snapshot.values()),
    }
