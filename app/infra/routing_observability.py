"""
app/infra/routing_observability.py
==================================
路由跳过、回退与规则命中可观察性深模块（与 UsageWindowTracker / ModelHealthGovernor 同级）。
由 UsageTracker 在 self._lock 互斥域内委派调用，本身保持无锁且直接操作共享 UsageStats 字典。
"""

from __future__ import annotations

from typing import Any, Dict

from loguru import logger

from app.core.schemas import UsageStats


class RoutingObservabilityTracker:
    """记录并汇总路由跳过原因、回退事件与 rule_id 命中计数。"""

    def __init__(self, stats: UsageStats) -> None:
        self.stats = stats

    def record_skip(self, model_id: str, reason: str, rule_id: str = "") -> None:
        """记录被路由跳过的候选模型及原因，并同步当前评测作用域。"""
        safe_reason = reason or "unknown"
        safe_model = model_id or "unknown"
        self.stats.routing_skips_by_reason[safe_reason] = (
            self.stats.routing_skips_by_reason.get(safe_reason, 0) + 1
        )
        self.stats.routing_skips_by_model[safe_model] = (
            self.stats.routing_skips_by_model.get(safe_model, 0) + 1
        )
        from app.core.evaluation.telemetry import record_active_routing_skip
        record_active_routing_skip(safe_reason)

    def record_fallback(
        self,
        from_id: str,
        to_id: str,
        reason: str,
        rule_id: str = "",
    ) -> None:
        """记录路由回退事件，并同步当前评测作用域。"""
        safe_reason = reason or "unknown"
        self.stats.routing_fallbacks_by_reason[safe_reason] = (
            self.stats.routing_fallbacks_by_reason.get(safe_reason, 0) + 1
        )
        logger.info(
            f"🔀 [RoutingFallback] {from_id} -> {to_id} | reason={safe_reason} | rule={rule_id}"
        )
        from app.core.evaluation.telemetry import record_active_routing_fallback
        record_active_routing_fallback(safe_reason)

    def record_rule_hit(self, rule_id: str) -> None:
        """记录命中的路由规则 ID，并同步当前评测作用域。"""
        if not rule_id:
            return
        self.stats.routing_rule_hits[rule_id] = (
            self.stats.routing_rule_hits.get(rule_id, 0) + 1
        )
        from app.core.evaluation.telemetry import record_active_rule_hit
        record_active_rule_hit(rule_id)

    def snapshot(self) -> Dict[str, Any]:
        """生成可观察性快照（调用方须持锁以确保 dict 拷贝原子性）。"""
        skips_by_reason = dict(self.stats.routing_skips_by_reason)
        skips_by_model = dict(self.stats.routing_skips_by_model)
        fallbacks_by_reason = dict(self.stats.routing_fallbacks_by_reason)
        rule_hits = dict(self.stats.routing_rule_hits)
        return {
            "total_skips": sum(skips_by_reason.values()),
            "total_fallbacks": sum(fallbacks_by_reason.values()),
            "skips_by_reason": skips_by_reason,
            "skips_by_model": skips_by_model,
            "fallbacks_by_reason": fallbacks_by_reason,
            "rule_hits": rule_hits,
        }
