"""
app/core/evaluation/telemetry.py
================================
Context-isolated per-case telemetry collector (`eval_telemetry_scope`) and
thread-safe bounded runtime telemetry ring buffer (`runtime_telemetry_ring`).
"""

from __future__ import annotations

import contextvars
import threading
import time
from collections import deque
from contextlib import contextmanager
from dataclasses import dataclass, field
from typing import Any, Deque, Dict, Iterator, List, Optional

from app.core.evaluation.models import RuntimeRequestSample, ToolCallTrace
from app.core.evaluation.scorers import compute_percentile


@dataclass
class EvalTelemetryScope:
    """Mutable accumulator isolated to one async/sync evaluation case via ContextVar."""

    start_ts: float = field(default_factory=time.perf_counter)
    ttft_ms: Optional[float] = None
    tool_traces: List[ToolCallTrace] = field(default_factory=list)
    input_tokens: int = 0
    output_tokens: int = 0
    cached_input_tokens: int = 0
    cost_usd: float = 0.0
    models_used: Dict[str, int] = field(default_factory=dict)
    cost_by_model: Dict[str, float] = field(default_factory=dict)
    routing_skip_count: int = 0
    routing_fallback_count: int = 0
    routing_skips_by_reason: Dict[str, int] = field(default_factory=dict)
    routing_fallbacks_by_reason: Dict[str, int] = field(default_factory=dict)
    routing_rule_hits: Dict[str, int] = field(default_factory=dict)
    _lock: threading.Lock = field(default_factory=threading.Lock, repr=False)

    def mark_first_token(self) -> Optional[float]:
        """Record elapsed ms from scope start on the first non-empty streamed token."""
        with self._lock:
            if self.ttft_ms is None:
                self.ttft_ms = round((time.perf_counter() - self.start_ts) * 1000.0, 2)
            return self.ttft_ms

    def record_llm_usage(
        self,
        model_id: str,
        input_tokens: int,
        output_tokens: int,
        cost_usd: float,
        cached_input_tokens: int = 0,
    ) -> None:
        """Accumulate real token and cost attribution per model within this case."""
        total = max(0, int(input_tokens)) + max(0, int(output_tokens))
        safe_cost = max(0.0, float(cost_usd))
        safe_model = str(model_id or "unknown")
        with self._lock:
            self.input_tokens += max(0, int(input_tokens))
            self.output_tokens += max(0, int(output_tokens))
            self.cached_input_tokens += max(0, int(cached_input_tokens or 0))
            self.cost_usd += safe_cost
            self.models_used[safe_model] = self.models_used.get(safe_model, 0) + total
            self.cost_by_model[safe_model] = round(
                self.cost_by_model.get(safe_model, 0.0) + safe_cost, 8
            )

    def record_tool_call(self, trace: ToolCallTrace) -> None:
        """Append a structured tool execution trace."""
        with self._lock:
            self.tool_traces.append(trace)

    def record_routing_skip(self, reason: str) -> None:
        """Accumulate a routing skip event inside this evaluation case."""
        safe_reason = str(reason or "unknown")
        with self._lock:
            self.routing_skip_count += 1
            self.routing_skips_by_reason[safe_reason] = (
                self.routing_skips_by_reason.get(safe_reason, 0) + 1
            )

    def record_routing_fallback(self, reason: str) -> None:
        """Accumulate a routing fallback event inside this evaluation case."""
        safe_reason = str(reason or "unknown")
        with self._lock:
            self.routing_fallback_count += 1
            self.routing_fallbacks_by_reason[safe_reason] = (
                self.routing_fallbacks_by_reason.get(safe_reason, 0) + 1
            )

    def record_rule_hit(self, rule_id: str) -> None:
        """Accumulate a routing rule hit inside this evaluation case."""
        safe_rule = str(rule_id or "").strip()
        if not safe_rule:
            return
        with self._lock:
            self.routing_rule_hits[safe_rule] = self.routing_rule_hits.get(safe_rule, 0) + 1

    def elapsed_ms(self) -> float:
        """Return elapsed wall-clock latency in milliseconds."""
        return round((time.perf_counter() - self.start_ts) * 1000.0, 2)


_active_eval_scope: contextvars.ContextVar[Optional[EvalTelemetryScope]] = contextvars.ContextVar(
    "argus_active_eval_scope", default=None
)


@contextmanager
def eval_telemetry_scope() -> Iterator[EvalTelemetryScope]:
    """Activate a fresh per-case EvalTelemetryScope and restore previous context on exit."""
    scope = EvalTelemetryScope()
    token = _active_eval_scope.set(scope)
    try:
        yield scope
    finally:
        _active_eval_scope.reset(token)


def get_active_eval_scope() -> Optional[EvalTelemetryScope]:
    """Return currently active EvalTelemetryScope if inside an evaluation run."""
    return _active_eval_scope.get()


def mark_active_first_token() -> Optional[float]:
    """Zero-overhead hook called on first streamed token; records TTFT when scope is active."""
    scope = _active_eval_scope.get()
    if scope is None:
        return None
    return scope.mark_first_token()


def record_active_llm_usage(
    model_id: str,
    input_tokens: int,
    output_tokens: int,
    cost_usd: float,
    cached_input_tokens: int = 0,
) -> None:
    """Zero-overhead hook called from UsageTracker; accumulates tokens/cost when active."""
    scope = _active_eval_scope.get()
    if scope is None:
        return
    scope.record_llm_usage(
        model_id,
        input_tokens,
        output_tokens,
        cost_usd,
        cached_input_tokens=cached_input_tokens,
    )


def record_active_tool_call(trace: ToolCallTrace) -> None:
    """Zero-overhead hook called from ToolEngine; records tool trace when active."""
    scope = _active_eval_scope.get()
    if scope is None:
        return
    scope.record_tool_call(trace)


def record_active_routing_skip(reason: str) -> None:
    """Zero-overhead hook called from UsageTracker; records routing skip when active."""
    scope = _active_eval_scope.get()
    if scope is None:
        return
    scope.record_routing_skip(reason)


def record_active_routing_fallback(reason: str) -> None:
    """Zero-overhead hook called from UsageTracker; records routing fallback when active."""
    scope = _active_eval_scope.get()
    if scope is None:
        return
    scope.record_routing_fallback(reason)


def record_active_rule_hit(rule_id: str) -> None:
    """Zero-overhead hook called from UsageTracker; records routing rule hit when active."""
    scope = _active_eval_scope.get()
    if scope is None:
        return
    scope.record_rule_hit(rule_id)


class RuntimeTelemetryRing:
    """Thread-safe bounded ring buffer capturing real online streaming request metrics."""

    def __init__(self, maxlen: int = 200) -> None:
        self._samples: Deque[RuntimeRequestSample] = deque(maxlen=max(10, int(maxlen)))
        self._lock = threading.Lock()

    def record_request(self, sample: RuntimeRequestSample) -> None:
        """Append a completed request telemetry sample."""
        with self._lock:
            self._samples.append(sample)

    def clear(self) -> None:
        """Reset all stored runtime samples."""
        with self._lock:
            self._samples.clear()

    def get_snapshot(self) -> Dict[str, Any]:
        """Compute live TTFT P50/P95, E2E latency, tool success rate, and cost averages."""
        with self._lock:
            items = list(self._samples)

        count = len(items)
        if count == 0:
            return {
                "sample_count": 0,
                "ttft_sample_count": 0,
                "ttft_p50_ms": None,
                "ttft_p95_ms": None,
                "ttft_avg_ms": None,
                "e2e_p50_ms": None,
                "e2e_p95_ms": None,
                "e2e_avg_ms": None,
                "tool_calls_total": 0,
                "tool_success_rate": None,
                "avg_tokens_per_request": None,
                "avg_cost_usd_per_request": None,
                "recent_samples": [],
            }

        ttfts = [s.ttft_ms for s in items if s.ttft_ms is not None]
        e2es = [s.e2e_latency_ms for s in items]
        tool_total = sum(s.tool_calls_total for s in items)
        tool_ok = sum(s.tool_success_count for s in items)
        total_tokens = sum(s.total_tokens for s in items)
        total_cost = sum(s.cost_usd for s in items)

        return {
            "sample_count": count,
            "ttft_sample_count": len(ttfts),
            "ttft_p50_ms": compute_percentile(ttfts, 50.0),
            "ttft_p95_ms": compute_percentile(ttfts, 95.0),
            "ttft_avg_ms": round(sum(ttfts) / len(ttfts), 2) if ttfts else None,
            "e2e_p50_ms": compute_percentile(e2es, 50.0),
            "e2e_p95_ms": compute_percentile(e2es, 95.0),
            "e2e_avg_ms": round(sum(e2es) / count, 2),
            "tool_calls_total": tool_total,
            "tool_success_rate": round(tool_ok / tool_total, 4) if tool_total > 0 else None,
            "avg_tokens_per_request": round(total_tokens / count, 2),
            "avg_cost_usd_per_request": round(total_cost / count, 6),
            "recent_samples": [s.model_dump() for s in items[-20:]][::-1],
        }


def record_stream_runtime_sample(
    *,
    session_id: str,
    model_id: str,
    ttft_ms: Optional[float],
    e2e_latency_ms: float,
    tool_calls_total: int,
    tool_success_count: int,
    total_tokens: int = 0,
    cost_usd: float = 0.0,
) -> None:
    """Record a completed streaming turn into the process-wide runtime telemetry ring."""
    scope = _active_eval_scope.get()
    eff_tokens = scope.input_tokens + scope.output_tokens if (scope and total_tokens == 0) else total_tokens
    eff_cost = scope.cost_usd if (scope and cost_usd == 0.0) else cost_usd
    try:
        from cores.capabilities.registry import CapabilityRegistry

        active_caps = CapabilityRegistry.snapshot().enabled_ids
    except Exception:
        active_caps = []
    runtime_telemetry_ring.record_request(
        RuntimeRequestSample(
            session_id=session_id,
            model_id=model_id or "default",
            ttft_ms=ttft_ms,
            e2e_latency_ms=round(e2e_latency_ms, 2),
            tool_calls_total=tool_calls_total,
            tool_success_count=tool_success_count,
            total_tokens=int(eff_tokens),
            cost_usd=round(float(eff_cost), 8),
            active_capabilities=active_caps,
        )
    )


runtime_telemetry_ring = RuntimeTelemetryRing()
