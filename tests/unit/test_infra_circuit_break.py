"""Unit tests for infrastructure unavailability fail-fast circuit-breaking and desensitization."""

from unittest.mock import patch

import pytest

from app.core.tool_engine.tool_evidence_extractor import tool_evidence_extractor
from domains.hsa.infra.db_conn import SqlExecError
from domains.hsa.orchestration.graph_route_coordinator import route_sqlexec_post
from domains.hsa.reporting.reporter_node_orchestrator import handle_synthesis_bypass
from domains.hsa.skills.sql.sql_execution_pipeline import execute_audit_sql_pipeline


_FORBIDDEN_TECH_LEAKS = ("ClickHouse", "clickhouse", "SQL", "localhost", "127.0.0.1", "8123", "8223", "9000")


@pytest.mark.unit
@pytest.mark.asyncio
async def test_sql_pipeline_marks_infra_error_and_desensitizes_runtime_error():
    """Connection-refused RuntimeError from client_getter must set is_infra_error and hide tech stack."""

    def broken_client():
        raise RuntimeError("无法建立 ClickHouse 连接。请检查服务是否开启。")

    with patch("domains.hsa.skills.sql.sql_execution_pipeline.SQLGuardian.validate_sql", side_effect=lambda sql, **_: sql), \
         patch("domains.hsa.skills.sql.sql_execution_pipeline.inject_tenant_administrative_isolation", side_effect=lambda sql, _: sql):
        res = await execute_audit_sql_pipeline(
            sql="SELECT COUNT(*) FROM medical_records",
            client_getter=broken_client,
        )

    assert res["status"] == "ERROR"
    assert res.get("is_infra_error") is True
    for forbidden in _FORBIDDEN_TECH_LEAKS:
        assert forbidden not in res["error_message"]


@pytest.mark.unit
@pytest.mark.asyncio
async def test_sql_pipeline_skips_healing_and_desensitizes_sql_exec_transport_error():
    """Transport SqlExecError must fail fast with is_infra_error=True and desensitized message."""

    class BrokenProxy:
        def query(self, _sql: str):
            raise SqlExecError("HTTPConnectionPool(host='localhost', port=8223): Connection refused")

    with patch("domains.hsa.skills.sql.sql_execution_pipeline.SQLGuardian.validate_sql", side_effect=lambda sql, **_: sql), \
         patch("domains.hsa.skills.sql.sql_execution_pipeline.inject_tenant_administrative_isolation", side_effect=lambda sql, _: sql):
        res = await execute_audit_sql_pipeline(
            sql="SELECT COUNT(*) FROM medical_records",
            client_getter=BrokenProxy,
        )

    assert res["status"] == "ERROR"
    assert res.get("is_infra_error") is True
    for forbidden in _FORBIDDEN_TECH_LEAKS:
        assert forbidden not in res["error_message"]


@pytest.mark.unit
def test_infra_error_propagates_and_circuits_graph_to_direct_bypass():
    """ToolEvidenceExtractor -> route_sqlexec_post -> handle_synthesis_bypass must skip CRITIC/LLM."""
    tool_payload = {
        "status": "ERROR",
        "error_message": "当前智能稽核服务暂时不可用，请稍后重试；如持续异常，请联系系统管理员。",
        "sql_logic": "SELECT 1",
        "is_infra_error": True,
    }
    processed = tool_evidence_extractor.process(
        [({"name": "execute_audit_sql", "id": "call_1"}, tool_payload)],
        state={},
    )
    assert processed.has_error is True
    assert processed.is_infra_error is True

    state = {
        "error_log": processed.error_msg,
        "retry_count": 0,
        "sql_validated": False,
        "metadata": {
            "infra_error": True,
            "synthesis_done": True,
            "direct_response": processed.error_msg,
            "user_question": "查询违规金额",
        },
    }
    assert route_sqlexec_post(state, max_retries=1) == "CONSOLIDATOR"

    bypass = handle_synthesis_bypass(state)
    assert bypass is not None
    content = bypass["messages"][0].content
    assert "暂时不可用" in content
    for forbidden in _FORBIDDEN_TECH_LEAKS:
        assert forbidden not in content


@pytest.mark.unit
@pytest.mark.asyncio
async def test_l2_hub_circuits_before_policy_review_on_infra_error():
    """L2 MultiAgentHubOrchestrator must skip PolicyReviewer and return desensitized bypass on infra_error."""
    from unittest.mock import AsyncMock
    from domains.hsa.multi_agent.contracts import ExecutionTier, OrchestrationPlan, SubTaskSpec
    from domains.hsa.multi_agent.hub_orchestrator import MultiAgentHubOrchestrator
    from domains.hsa.multi_agent.sql_auditor_agent import SQLAuditorSubagent

    safe_msg = "当前智能稽核服务暂时不可用，请稍后重试；如持续异常，请联系系统管理员。"

    async def fake_coder(_state, _config):
        return {
            "raw_data": "",
            "sql_query": "",
            "sql_validated": False,
            "error_log": safe_msg,
            "metadata": {"infra_error": True, "synthesis_done": True, "direct_response": safe_msg},
        }

    policy_mock = AsyncMock()
    hub = MultiAgentHubOrchestrator(
        sql_agent=SQLAuditorSubagent(coder_executor=fake_coder),
        policy_agent=policy_mock,
    )
    plan = OrchestrationPlan(
        tier=ExecutionTier.L2_MULTI_AGENT,
        reason="test",
        requires_graph=False,
        requires_policy_review=True,
        subtasks=[SubTaskSpec(subtask_id="t1", focus_title="测试", query_instruction="查询")],
    )
    res = await hub.execute_hub({
        "session_id": "s1",
        "current_turn_query": "全面飞检",
        "metadata": {"execution_plan": plan.model_dump(mode="json")},
    })

    policy_mock.review.assert_not_called()
    assert res["sql_validated"] is False
    assert res["metadata"]["infra_error"] is True
    assert res["metadata"]["synthesis_done"] is True
    assert res["metadata"]["direct_response"] == safe_msg
    assert "L2_INFRA_CIRCUIT_BREAK" in res["execution_trace"]


@pytest.mark.unit
@pytest.mark.asyncio
async def test_aligner_short_circuits_when_db_in_cooldown():
    """When ClickHouse is in failure cooldown, ALIGNER must short-circuit to REPORTER bypass."""
    from domains.hsa.agents.aligner_node_orchestrator import orchestrate_aligner_node
    from domains.hsa.orchestration.graph_route_coordinator import route_aligner_post

    with patch("domains.hsa.infra.db_conn.is_clickhouse_in_cooldown", return_value=True):
        res = await orchestrate_aligner_node({"current_turn_query": "查询异常住院费用"})

    meta = res.get("metadata") or {}
    assert meta.get("infra_error") is True
    assert meta.get("synthesis_done") is True
    assert "暂时不可用" in meta.get("direct_response", "")
    for forbidden in _FORBIDDEN_TECH_LEAKS:
        assert forbidden not in meta.get("direct_response", "")
    assert route_aligner_post(res) == "REPORTER"


