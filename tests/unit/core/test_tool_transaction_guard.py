"""
tests/unit/core/test_tool_transaction_guard.py
==============================================
Offline unit tests for TransactionalToolGuard / CompensationScope / IdempotencyLedger
and its MultiAgentHubOrchestrator integration.
"""

from __future__ import annotations

import json
from typing import List
from unittest.mock import AsyncMock

import pytest

from app.core.tool_engine.transaction_guard import (
    CompensationScope,
    HITLApprovalRequiredError,
    IdempotencyLedger,
    ToolEffectLevel,
    ToolErrorPolicy,
    ToolExecutionSpec,
)
from domains.hsa.multi_agent.contracts import (
    ExecutionTier,
    GraphClueArtifact,
    OrchestrationPlan,
    ReviewVerdictArtifact,
    SQLAuditArtifact,
    SubTaskSpec,
)
from domains.hsa.multi_agent.hub_orchestrator import MultiAgentHubOrchestrator


@pytest.mark.asyncio
async def test_read_only_retry_bounded_success_and_exhaustion():
    spec = ToolExecutionSpec(
        tool_name="ch_sql",
        effect_level=ToolEffectLevel.READ_ONLY,
        error_policy=ToolErrorPolicy.RETRY_BOUNDED,
        max_retries=2,
    )
    attempts = 0

    async def flaky_ok():
        nonlocal attempts
        attempts += 1
        if attempts < 3:
            raise TimeoutError("transient read timeout")
        return {"rows": 12}

    async with CompensationScope("s-retry") as scope:
        res = await scope.execute_guarded(spec, flaky_ok)
    assert res == {"rows": 12}
    assert attempts == 3

    always_fail_calls = 0

    async def always_fail():
        nonlocal always_fail_calls
        always_fail_calls += 1
        raise RuntimeError("persistent db error")

    with pytest.raises(RuntimeError, match="persistent db error"):
        async with CompensationScope("s-retry-fail") as scope:
            await scope.execute_guarded(spec, always_fail)
    assert always_fail_calls == 3


@pytest.mark.asyncio
async def test_degrade_with_disclosure_and_fail_closed():
    deg_spec = ToolExecutionSpec(
        tool_name="neo4j_graph",
        effect_level=ToolEffectLevel.READ_ONLY,
        error_policy=ToolErrorPolicy.DEGRADE_WITH_DISCLOSURE,
        disclosure_label="图谱服务超时，已降级为关系表查询",
    )
    closed_spec = ToolExecutionSpec(
        tool_name="primary_sql",
        effect_level=ToolEffectLevel.READ_ONLY,
        error_policy=ToolErrorPolicy.FAIL_CLOSED,
    )

    async with CompensationScope("s-deg") as scope:
        out = await scope.execute_guarded(
            deg_spec,
            lambda: (_ for _ in ()).throw(ConnectionError("neo4j down")),
            fallback_value={"degraded": True},
        )
        assert out == {"degraded": True}
        assert len(scope.degraded_steps) == 1
        assert "已降级" in scope.degraded_steps[0].disclosure

        with pytest.raises(ValueError, match="fatal sql"):
            await scope.execute_guarded(closed_spec, lambda: (_ for _ in ()).throw(ValueError("fatal sql")))


@pytest.mark.asyncio
async def test_persistent_write_idempotency_and_hitl_gate():
    ledger = IdempotencyLedger(ttl_seconds=60.0, max_entries=10)
    write_spec = ToolExecutionSpec(
        tool_name="issue_audit_ticket",
        effect_level=ToolEffectLevel.PERSISTENT_WRITE,
        error_policy=ToolErrorPolicy.COMPENSATE_AND_ABORT,
        requires_hitl=True,
    )
    executed = 0

    def do_write():
        nonlocal executed
        executed += 1
        return {"ticket_id": "T-100"}

    async with CompensationScope("s-write", tenant_id="t1", user_id="u1", idempotency_ledger=ledger) as scope:
        with pytest.raises(ValueError, match="idempotency_key"):
            await scope.execute_guarded(write_spec, do_write, hitl_approved=True)

        with pytest.raises(HITLApprovalRequiredError):
            await scope.execute_guarded(write_spec, do_write, idempotency_key="req-1", hitl_approved=False)

        first = await scope.execute_guarded(write_spec, do_write, idempotency_key="req-1", hitl_approved=True)
        second = await scope.execute_guarded(write_spec, do_write, idempotency_key="req-1", hitl_approved=False)

    assert first == {"ticket_id": "T-100"}
    assert second == {"ticket_id": "T-100"}
    assert executed == 1


@pytest.mark.asyncio
async def test_lifo_saga_rollback_order_failure_isolation_and_ephemeral_cleanup():
    events: List[str] = []
    ephemeral_spec = ToolExecutionSpec(
        tool_name="sideload_temp",
        effect_level=ToolEffectLevel.EPHEMERAL_STATE,
        error_policy=ToolErrorPolicy.FAIL_CLOSED,
    )
    write_spec = ToolExecutionSpec(
        tool_name="write_step",
        effect_level=ToolEffectLevel.PERSISTENT_WRITE,
        error_policy=ToolErrorPolicy.FAIL_CLOSED,
    )

    async with CompensationScope("s-normal") as scope:
        tbl = await scope.execute_guarded(
            ephemeral_spec,
            lambda: "tmp_tbl_ok",
            compensate_fn=lambda name: events.append(f"drop:{name}"),
        )
        assert tbl == "tmp_tbl_ok"
    assert events == ["drop:tmp_tbl_ok"]

    events.clear()
    with pytest.raises(RuntimeError, match="boom"):
        async with CompensationScope("s-err") as scope:
            await scope.execute_guarded(
                ephemeral_spec,
                lambda: "tmp_1",
                compensate_fn=lambda name: events.append(f"comp1:{name}"),
            )
            await scope.execute_guarded(
                write_spec,
                lambda: "w_2",
                idempotency_key="k2",
                compensate_fn=lambda _val: (_ for _ in ()).throw(OSError("comp2 failed")),
            )
            scope.register_compensation("comp3", lambda: events.append("comp3"))
            raise RuntimeError("boom")

    assert events == ["comp3", "comp1:tmp_1"]
    assert [r.name for r in scope.compensation_records] == ["comp3", "write_step:compensate", "sideload_temp:compensate"]
    assert scope.compensation_records[1].succeeded is False


@pytest.mark.asyncio
async def test_hub_orchestrator_discloses_graph_degradation_and_cleans_temp_on_sql_error(monkeypatch):
    dropped: List[str] = []
    monkeypatch.setattr(
        "domains.hsa.skills.federated.federated_sideload_buffer.federated_sideload_buffer.drop_temp_table",
        lambda tbl: dropped.append(tbl) or True,
    )

    mock_graph = AsyncMock()
    mock_graph.investigate.side_effect = ConnectionError("Neo4j unreachable")
    mock_sql = AsyncMock()
    mock_sql.run_parallel.return_value = [
        SQLAuditArtifact(
            subtask_id="d1",
            focus_title="主数仓明细",
            sql_query="SELECT 1",
            raw_data=json.dumps([{"medfee_sumamt": 100.0}], ensure_ascii=False),
            row_count=1,
            total_amount=100.0,
            validated=True,
        )
    ]
    mock_policy = AsyncMock()
    mock_policy.review.return_value = ReviewVerdictArtifact(verdict="PASS", adjusted_summary="仅主数仓复核。")

    plan = OrchestrationPlan(
        tier=ExecutionTier.L2_MULTI_AGENT,
        requires_graph=True,
        requires_policy_review=True,
        subtasks=[SubTaskSpec(subtask_id="d1", focus_title="主数仓明细", query_instruction="查")],
        reason="图谱降级披露验证",
    )
    hub = MultiAgentHubOrchestrator(graph_agent=mock_graph, sql_agent=mock_sql, policy_agent=mock_policy)
    patch_res = await hub.execute_hub(
        {"session_id": "s-deg", "metadata": {"execution_plan": plan.model_dump(mode="json")}}
    )
    assert "降级与风险披露" in patch_res["messages"][0].content
    assert len(patch_res["degraded_steps"]) == 1

    mock_graph2 = AsyncMock()
    mock_graph2.investigate.return_value = GraphClueArtifact(succeeded=True, temp_table="fqz_temp_cleanup_err", entity_count=2)
    mock_sql2 = AsyncMock()
    mock_sql2.run_parallel.side_effect = RuntimeError("ClickHouse unavailable")
    hub2 = MultiAgentHubOrchestrator(graph_agent=mock_graph2, sql_agent=mock_sql2, policy_agent=mock_policy)

    with pytest.raises(RuntimeError, match="ClickHouse unavailable"):
        await hub2.execute_hub({"session_id": "s-err", "metadata": {"execution_plan": plan.model_dump(mode="json")}})
    assert dropped == ["fqz_temp_cleanup_err"]
