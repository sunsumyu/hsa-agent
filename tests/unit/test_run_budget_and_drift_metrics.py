"""Unit tests for domain-agnostic RunBudgetGuard and drift eval metrics."""

import pytest

from app.core.evaluation.models import CaseEvalMetrics
from app.core.evaluation.scorers import aggregate_metrics
from app.core.guardrails.run_budget_guard import (
    RunBudgetExceededError,
    RunBudgetPolicy,
    record_run_budget_usage,
    run_budget_scope,
)


@pytest.mark.unit
def test_run_budget_scope_trips_on_token_or_step_overflow():
    policy = RunBudgetPolicy(max_total_tokens=100, max_steps=3)
    with pytest.raises(RunBudgetExceededError, match="RUN_TOKEN_BUDGET_EXCEEDED"):
        with run_budget_scope(policy):
            record_run_budget_usage(tokens=60, steps=1)
            record_run_budget_usage(tokens=50, steps=1)

    with pytest.raises(RunBudgetExceededError, match="RUN_STEP_BUDGET_EXCEEDED"):
        with run_budget_scope(RunBudgetPolicy(max_steps=2)):
            record_run_budget_usage(tokens=10, steps=1)
            record_run_budget_usage(tokens=10, steps=1)
            record_run_budget_usage(tokens=10, steps=1)


@pytest.mark.unit
def test_aggregate_metrics_computes_drift_indicators():
    cases = [
        CaseEvalMetrics(case_id="c1", suite="s", question="q1", passed=True, turns=2, plan_revisions=1, rollback_count=0),
        CaseEvalMetrics(case_id="c2", suite="s", question="q2", passed=False, turns=4, plan_revisions=3, rollback_count=1),
    ]
    summary = aggregate_metrics(cases)
    assert summary.avg_turns_per_case == 3.0
    assert summary.avg_plan_revisions == 2.0
    assert summary.rollback_rate == 0.5
