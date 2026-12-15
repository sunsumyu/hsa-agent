"""Channel-isolated three-state sliding-window circuit breaker."""

from __future__ import annotations

import logging
import threading
import time
from dataclasses import dataclass
from enum import Enum
from typing import Any, Callable, Dict, Optional

from app.core.governance.audit_trail import get_audit_trail
from app.core.governance.policy_engine import CircuitBreakerPolicy, get_governance_policy

logger = logging.getLogger(__name__)


class CircuitState(str, Enum):
    """Three-state circuit breaker lifecycle."""

    CLOSED = "CLOSED"
    OPEN = "OPEN"
    HALF_OPEN = "HALF_OPEN"


class ChannelCircuitOpenError(RuntimeError):
    """Raised when a channel circuit breaker rejects a call while OPEN or probe-saturated."""

    def __init__(self, channel: str, retry_after: float) -> None:
        self.channel = channel
        self.retry_after = max(0.0, float(retry_after))
        super().__init__(
            f"Circuit breaker OPEN for channel '{channel}'; retry after {self.retry_after:.1f}s"
        )


@dataclass
class _WindowBucket:
    bucket_id: int = -1
    total: int = 0
    errors: int = 0


def _emit_transition_audit(
    channel: str,
    from_state: CircuitState,
    to_state: CircuitState,
    reason: str,
) -> None:
    """Safely record circuit breaker state transitions to AuditTrail."""
    if to_state not in (CircuitState.OPEN, CircuitState.CLOSED):
        return
    try:
        get_audit_trail().record(
            event_type="circuit_breaker",
            action=f"{channel}:{from_state.value}->{to_state.value}",
            outcome=to_state.value.lower(),
            input_summary=reason,
            params_sanitized={
                "channel": channel,
                "from_state": from_state.value,
                "to_state": to_state.value,
                "reason": reason,
            },
        )
    except Exception as exc:
        logger.debug("Failed to record circuit breaker audit transition: %s", exc)


class SlidingWindowCircuitBreaker:
    """Thread-safe three-state sliding-window circuit breaker for a single channel."""

    def __init__(
        self,
        channel: str,
        *,
        window_seconds: int = 300,
        bucket_seconds: int = 10,
        error_rate: float = 0.2,
        min_samples: int = 10,
        cooldown_seconds: int = 60,
        half_open_max_probes: int = 2,
        enabled: bool = True,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.channel = channel
        self._window_seconds = max(1, int(window_seconds))
        self._bucket_seconds = max(1, int(bucket_seconds))
        self._bucket_count = max(1, (self._window_seconds + self._bucket_seconds - 1) // self._bucket_seconds)
        self._error_rate = float(error_rate)
        self._min_samples = max(1, int(min_samples))
        self._cooldown_seconds = max(0.0, float(cooldown_seconds))
        self._half_open_max_probes = max(1, int(half_open_max_probes))
        self._enabled = bool(enabled)
        self._clock = clock

        self._lock = threading.Lock()
        self._state = CircuitState.CLOSED
        self._opened_at: float = 0.0
        self._half_open_probes: int = 0
        self._half_open_successes: int = 0
        self._buckets = [_WindowBucket() for _ in range(self._bucket_count)]

    @property
    def state(self) -> CircuitState:
        with self._lock:
            return self._state

    def before_call(self) -> None:
        """Check whether a call is permitted; transition OPEN -> HALF_OPEN after cooldown."""
        if not self._enabled:
            return
        with self._lock:
            if self._state == CircuitState.OPEN:
                elapsed = self._clock() - self._opened_at
                if elapsed < self._cooldown_seconds:
                    raise ChannelCircuitOpenError(self.channel, self._cooldown_seconds - elapsed)
                self._state = CircuitState.HALF_OPEN
                self._half_open_probes = 0
                self._half_open_successes = 0

            if self._state == CircuitState.HALF_OPEN:
                if self._half_open_probes >= self._half_open_max_probes:
                    raise ChannelCircuitOpenError(self.channel, self._cooldown_seconds)
                self._half_open_probes += 1

    def record_success(self) -> None:
        """Record a successful call and close the circuit if all HALF_OPEN probes pass."""
        if not self._enabled:
            return
        audit_args: Optional[tuple[CircuitState, CircuitState, str]] = None
        with self._lock:
            if self._state == CircuitState.HALF_OPEN:
                self._half_open_successes += 1
                if self._half_open_successes >= self._half_open_max_probes:
                    prev = self._state
                    self._transition_to_closed_locked()
                    audit_args = (prev, CircuitState.CLOSED, "half_open_probes_succeeded")
            elif self._state == CircuitState.CLOSED:
                self._record_sample_locked(is_error=False)
        if audit_args is not None:
            _emit_transition_audit(self.channel, *audit_args)

    def record_failure(self) -> None:
        """Record an infrastructure failure and trip OPEN if thresholds are exceeded."""
        if not self._enabled:
            return
        audit_args: Optional[tuple[CircuitState, CircuitState, str]] = None
        with self._lock:
            if self._state == CircuitState.HALF_OPEN:
                prev = self._state
                self._transition_to_open_locked()
                audit_args = (prev, CircuitState.OPEN, "half_open_probe_failed")
            elif self._state == CircuitState.CLOSED:
                self._record_sample_locked(is_error=True)
                total, errors = self._window_counts_locked()
                if total >= self._min_samples and (errors / total) > self._error_rate:
                    prev = self._state
                    self._transition_to_open_locked()
                    audit_args = (
                        prev,
                        CircuitState.OPEN,
                        f"error_rate={errors}/{total} exceeded {self._error_rate:.2f}",
                    )
        if audit_args is not None:
            _emit_transition_audit(self.channel, *audit_args)

    def reset(self) -> None:
        """Manually restore CLOSED state and clear sliding-window buckets."""
        audit_args: Optional[tuple[CircuitState, CircuitState, str]] = None
        with self._lock:
            prev = self._state
            self._transition_to_closed_locked()
            if prev != CircuitState.CLOSED:
                audit_args = (prev, CircuitState.CLOSED, "manual_reset")
        if audit_args is not None:
            _emit_transition_audit(self.channel, *audit_args)

    def snapshot(self) -> Dict[str, Any]:
        """Return a thread-safe status snapshot for diagnostics and ops endpoints."""
        with self._lock:
            total, errors = self._window_counts_locked()
            return {
                "channel": self.channel,
                "state": self._state.value,
                "enabled": self._enabled,
                "total": total,
                "errors": errors,
                "error_rate": round(errors / total, 4) if total > 0 else 0.0,
                "min_samples": self._min_samples,
                "cooldown_seconds": self._cooldown_seconds,
            }

    def _record_sample_locked(self, *, is_error: bool) -> None:
        bucket_id = int(self._clock() // self._bucket_seconds)
        bucket = self._buckets[bucket_id % self._bucket_count]
        if bucket.bucket_id != bucket_id:
            bucket.bucket_id = bucket_id
            bucket.total = 0
            bucket.errors = 0
        bucket.total += 1
        if is_error:
            bucket.errors += 1

    def _window_counts_locked(self) -> tuple[int, int]:
        current_bucket = int(self._clock() // self._bucket_seconds)
        min_bucket = current_bucket - self._bucket_count + 1
        total = 0
        errors = 0
        for bucket in self._buckets:
            if bucket.bucket_id >= min_bucket:
                total += bucket.total
                errors += bucket.errors
        return total, errors

    def _transition_to_open_locked(self) -> None:
        self._state = CircuitState.OPEN
        self._opened_at = self._clock()
        self._half_open_probes = 0
        self._half_open_successes = 0

    def _transition_to_closed_locked(self) -> None:
        self._state = CircuitState.CLOSED
        self._opened_at = 0.0
        self._half_open_probes = 0
        self._half_open_successes = 0
        for bucket in self._buckets:
            bucket.bucket_id = -1
            bucket.total = 0
            bucket.errors = 0


class CircuitBreakerRegistry:
    """Registry managing isolated SlidingWindowCircuitBreaker instances per channel."""

    def __init__(
        self,
        *,
        policy: Optional[CircuitBreakerPolicy] = None,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._policy = policy
        self._clock = clock
        self._lock = threading.Lock()
        self._breakers: Dict[str, SlidingWindowCircuitBreaker] = {}

    def _active_policy(self) -> CircuitBreakerPolicy:
        if self._policy is not None:
            return self._policy
        return get_governance_policy().circuit_breaker

    def get(self, channel: str) -> SlidingWindowCircuitBreaker:
        with self._lock:
            breaker = self._breakers.get(channel)
            if breaker is None:
                cfg = self._active_policy()
                overrides = cfg.channels.get(channel, {})
                window_min = int(overrides.get("window_min", cfg.window_min))
                breaker = SlidingWindowCircuitBreaker(
                    channel,
                    window_seconds=window_min * 60,
                    error_rate=float(overrides.get("error_rate", cfg.error_rate)),
                    min_samples=int(overrides.get("min_samples", cfg.min_samples)),
                    cooldown_seconds=int(overrides.get("cooldown_seconds", cfg.cooldown_seconds)),
                    half_open_max_probes=int(
                        overrides.get("half_open_max_probes", cfg.half_open_max_probes)
                    ),
                    enabled=bool(overrides.get("enabled", cfg.enabled)),
                    clock=self._clock,
                )
                self._breakers[channel] = breaker
            return breaker

    def before_call(self, channel: str) -> None:
        self.get(channel).before_call()

    def record_success(self, channel: str) -> None:
        self.get(channel).record_success()

    def record_failure(self, channel: str) -> None:
        self.get(channel).record_failure()

    def reset(self, channel: str) -> None:
        self.get(channel).reset()

    def reset_all(self) -> None:
        with self._lock:
            breakers = list(self._breakers.values())
        for breaker in breakers:
            breaker.reset()

    def status(self) -> Dict[str, Dict[str, Any]]:
        with self._lock:
            items = list(self._breakers.items())
        return {channel: breaker.snapshot() for channel, breaker in items}


_REGISTRY: Optional[CircuitBreakerRegistry] = None
_REGISTRY_LOCK = threading.Lock()


def get_circuit_breakers() -> CircuitBreakerRegistry:
    """Return the process-wide singleton CircuitBreakerRegistry."""
    global _REGISTRY
    if _REGISTRY is None:
        with _REGISTRY_LOCK:
            if _REGISTRY is None:
                _REGISTRY = CircuitBreakerRegistry()
    return _REGISTRY
