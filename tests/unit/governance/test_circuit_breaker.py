"""Unit tests for SlidingWindowCircuitBreaker and CircuitBreakerRegistry."""

from __future__ import annotations

import pytest

from app.core.governance.circuit_breaker import (
    ChannelCircuitOpenError,
    CircuitBreakerRegistry,
    CircuitState,
    SlidingWindowCircuitBreaker,
    get_circuit_breakers,
)
from app.core.governance.policy_engine import CircuitBreakerPolicy


class FakeClock:
    """Deterministic monotonic clock for testing time windows without sleeping."""

    def __init__(self, initial: float = 1000.0) -> None:
        self.now = initial

    def __call__(self) -> float:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += seconds


def test_min_samples_cold_start_guard() -> None:
    clock = FakeClock()
    breaker = SlidingWindowCircuitBreaker(
        "clickhouse_sql",
        window_seconds=300,
        error_rate=0.2,
        min_samples=5,
        cooldown_seconds=60,
        half_open_max_probes=2,
        clock=clock,
    )

    # 4 consecutive failures (100% error rate) is below min_samples=5, so stays CLOSED.
    for _ in range(4):
        breaker.before_call()
        breaker.record_failure()

    assert breaker.state == CircuitState.CLOSED
    breaker.before_call()


def test_exceeding_error_rate_trips_open_and_raises() -> None:
    clock = FakeClock()
    breaker = SlidingWindowCircuitBreaker(
        "clickhouse_sql",
        window_seconds=300,
        error_rate=0.2,
        min_samples=5,
        cooldown_seconds=60,
        half_open_max_probes=2,
        clock=clock,
    )

    # 3 successes + 2 failures = 5 samples, 40% error rate > 20% -> OPEN
    for _ in range(3):
        breaker.before_call()
        breaker.record_success()
    for _ in range(2):
        breaker.before_call()
        breaker.record_failure()

    assert breaker.state == CircuitState.OPEN
    with pytest.raises(ChannelCircuitOpenError) as exc_info:
        breaker.before_call()

    assert exc_info.value.channel == "clickhouse_sql"
    assert exc_info.value.retry_after == pytest.approx(60.0)


def test_cooldown_half_open_probe_success_closes_and_clears_buckets() -> None:
    clock = FakeClock()
    breaker = SlidingWindowCircuitBreaker(
        "llm",
        window_seconds=300,
        error_rate=0.2,
        min_samples=5,
        cooldown_seconds=30,
        half_open_max_probes=2,
        clock=clock,
    )

    for _ in range(5):
        breaker.record_failure()
    assert breaker.state == CircuitState.OPEN

    clock.advance(29.0)
    with pytest.raises(ChannelCircuitOpenError) as exc_info:
        breaker.before_call()
    assert exc_info.value.retry_after == pytest.approx(1.0)

    # Cooldown elapsed -> first probe transitions OPEN -> HALF_OPEN
    clock.advance(1.0)
    breaker.before_call()
    assert breaker.state == CircuitState.HALF_OPEN

    # Second probe allowed; third probe blocked while half_open_max_probes=2
    breaker.before_call()
    with pytest.raises(ChannelCircuitOpenError):
        breaker.before_call()

    # Both probes succeed -> transitions back to CLOSED and clears old failure buckets
    breaker.record_success()
    assert breaker.state == CircuitState.HALF_OPEN
    breaker.record_success()
    assert breaker.state == CircuitState.CLOSED

    # Old failures were cleared; a single new failure must not immediately re-trip
    breaker.record_failure()
    assert breaker.state == CircuitState.CLOSED


def test_half_open_probe_failure_reopens_immediately() -> None:
    clock = FakeClock()
    breaker = SlidingWindowCircuitBreaker(
        "external_tool",
        window_seconds=300,
        error_rate=0.2,
        min_samples=5,
        cooldown_seconds=30,
        half_open_max_probes=2,
        clock=clock,
    )

    for _ in range(5):
        breaker.record_failure()
    assert breaker.state == CircuitState.OPEN

    clock.advance(30.0)
    breaker.before_call()
    assert breaker.state == CircuitState.HALF_OPEN

    breaker.record_failure()
    assert breaker.state == CircuitState.OPEN
    with pytest.raises(ChannelCircuitOpenError):
        breaker.before_call()


def test_sliding_window_expires_old_failures() -> None:
    clock = FakeClock()
    breaker = SlidingWindowCircuitBreaker(
        "llm",
        window_seconds=60,
        bucket_seconds=10,
        error_rate=0.2,
        min_samples=5,
        cooldown_seconds=30,
        half_open_max_probes=2,
        clock=clock,
    )

    # 4 failures at t=1000 (below min_samples=5)
    for _ in range(4):
        breaker.record_failure()
    assert breaker.state == CircuitState.CLOSED

    # Advance past the 60s window so those 4 failures expire
    clock.advance(70.0)
    for _ in range(4):
        breaker.record_success()
    breaker.record_failure()
    # 1 failure out of 5 = 20% (not exceeding 20%) -> stays CLOSED
    assert breaker.state == CircuitState.CLOSED


def test_channel_isolation_and_manual_reset() -> None:
    clock = FakeClock()
    policy = CircuitBreakerPolicy(
        enabled=True,
        window_min=5,
        error_rate=0.2,
        min_samples=5,
        cooldown_seconds=60,
        half_open_max_probes=2,
        channels={"clickhouse_sql": {}, "llm": {}},
    )
    registry = CircuitBreakerRegistry(policy=policy, clock=clock)

    for _ in range(5):
        registry.record_failure("clickhouse_sql")

    with pytest.raises(ChannelCircuitOpenError):
        registry.before_call("clickhouse_sql")

    # llm channel remains completely unaffected
    registry.before_call("llm")
    registry.record_success("llm")
    assert registry.get("llm").state == CircuitState.CLOSED

    # Manual reset restores CLOSED
    registry.reset("clickhouse_sql")
    assert registry.get("clickhouse_sql").state == CircuitState.CLOSED
    registry.before_call("clickhouse_sql")


def test_get_circuit_breakers_singleton() -> None:
    assert get_circuit_breakers() is get_circuit_breakers()
