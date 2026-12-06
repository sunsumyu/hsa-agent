"""
app.core.guardrails.run_budget_guard
====================================
Domain-agnostic run-level budget circuit breaker (tokens, USD cost, steps).
Configured uniformly in the generic core so individual domains (HSA, Legal, etc.)
do not reimplement ad-hoc budget checks.
"""

from __future__ import annotations

from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from typing import Iterator, Optional


class RunBudgetExceededError(RuntimeError):
    """Raised when an agent run exceeds its configured token, cost, or step budget."""


@dataclass(frozen=True)
class RunBudgetPolicy:
    """Configurable per-run hard limits; None disables a specific dimension."""

    max_total_tokens: Optional[int] = None
    max_cost_usd: Optional[float] = None
    max_steps: Optional[int] = None


class RunBudgetTracker:
    """Accumulates token/cost/step usage for a single run and trips on overflow."""

    def __init__(self, policy: Optional[RunBudgetPolicy] = None):
        self.policy = policy or RunBudgetPolicy()
        self.total_tokens: int = 0
        self.cost_usd: float = 0.0
        self.steps: int = 0

    def record(self, *, tokens: int = 0, cost_usd: float = 0.0, steps: int = 0) -> None:
        self.total_tokens += max(0, int(tokens))
        self.cost_usd += max(0.0, float(cost_usd))
        self.steps += max(0, int(steps))
        self.check()

    def check(self) -> None:
        if self.policy.max_total_tokens is not None and self.total_tokens > self.policy.max_total_tokens:
            raise RunBudgetExceededError(
                f"RUN_TOKEN_BUDGET_EXCEEDED: {self.total_tokens} > {self.policy.max_total_tokens}"
            )
        if self.policy.max_cost_usd is not None and self.cost_usd > self.policy.max_cost_usd:
            raise RunBudgetExceededError(
                f"RUN_COST_BUDGET_EXCEEDED: ${self.cost_usd:.4f} > ${self.policy.max_cost_usd:.4f}"
            )
        if self.policy.max_steps is not None and self.steps > self.policy.max_steps:
            raise RunBudgetExceededError(
                f"RUN_STEP_BUDGET_EXCEEDED: {self.steps} > {self.policy.max_steps}"
            )


_ACTIVE_BUDGET: ContextVar[Optional[RunBudgetTracker]] = ContextVar("_ACTIVE_BUDGET", default=None)


@contextmanager
def run_budget_scope(policy: Optional[RunBudgetPolicy] = None) -> Iterator[RunBudgetTracker]:
    """Activate a run-level budget tracker for the current async/sync execution scope."""
    tracker = RunBudgetTracker(policy=policy)
    token = _ACTIVE_BUDGET.set(tracker)
    try:
        yield tracker
    finally:
        _ACTIVE_BUDGET.reset(token)


def record_run_budget_usage(*, tokens: int = 0, cost_usd: float = 0.0, steps: int = 0) -> None:
    """Record usage into the active run budget scope if one is present."""
    tracker = _ACTIVE_BUDGET.get()
    if tracker is not None:
        tracker.record(tokens=tokens, cost_usd=cost_usd, steps=steps)
