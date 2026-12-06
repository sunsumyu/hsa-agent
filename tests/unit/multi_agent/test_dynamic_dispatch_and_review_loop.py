"""
tests/unit/multi_agent/test_dynamic_dispatch_and_review_loop.py
==============================================================
Offline tests covering:
- Hybrid rule-first + DynamicSupervisor bounded dispatch (with leakage/fallback guards)
- CoT-First XML PolicyReviewerSubagent revision directives & safety downgrades
- MultiAgentHubOrchestrator review -> SQL re-run closed loop with max_review_rounds=1 cap
- Temp table lifecycle preservation across revision passes
"""

from __future__ import annotations

import json
from unittest.mock import AsyncMock

import pytest
from langchain_core.messages import AIMessage

from domains.hsa.multi_agent.contracts import (
    ExecutionTier,
    GraphClueArtifact,
    OrchestrationPlan,
    ReviewVerdictArtifact,
    RevisionDirective,
    SQLAuditArtifact,
    SubTaskSpec,
)
from domains.hsa.multi_agent.dynamic_supervisor import (
    DynamicSupervisor,
    has_english_draft_leakage,
    needs_dynamic_dispatch,
    plan_execution_hybrid,
)
from domains.hsa.multi_agent.hub_orchestrator import MultiAgentHubOrchestrator
from domains.hsa.multi_agent.policy_reviewer_agent import PolicyReviewerSubagent
from domains.hsa.multi_agent.sql_auditor_agent import SQLAuditorSubagent
from domains.hsa.multi_agent.tier_classifier import classify_execution_plan


def test_needs_dynamic_dispatch_gating_rules():
    routine_q = "统计本月医保统筹基金结算总金额"
    routine_plan = classify_execution_plan(routine_q)
    assert needs_dynamic_dispatch(routine_q, routine_plan) is False
    assert needs_dynamic_dispatch(routine_q, routine_plan, {"fast_route_id": "R1"}) is False

    l2_q = "排查共用手机号团伙骗保"
    assert needs_dynamic_dispatch(l2_q, classify_execution_plan(l2_q)) is False

    nuance_q = "核查男性患者开具特定激素药品的明细并排除肿瘤治疗记录"
    assert needs_dynamic_dispatch(nuance_q, classify_execution_plan(nuance_q)) is True

    compound_q = "统计医保门诊超量开药异常明细并且顺便比对同一科室跨天重复住院"
    assert needs_dynamic_dispatch(compound_q, classify_execution_plan(compound_q)) is True


@pytest.mark.asyncio
async def test_dynamic_supervisor_parses_cot_xml_caps_subtasks_and_blocks_leakage():
    async def fake_llm(role, messages, **kwargs):
        subtasks = [
            {"subtask_id": f"d{i}", "focus_title": f"维度{i}", "query_instruction": f"查维度{i}"}
            for i in range(6)
        ]
        plan_json = json.dumps(
            {
                "tier": "L2_MULTI_AGENT",
                "requires_graph": True,
                "requires_policy_review": True,
                "reason": "涉及跨机构串通及临床排除",
                "subtasks": subtasks,
            },
            ensure_ascii=False,
        )
        return AIMessage(content=f"<analysis>存在多维串通且需法规豁免筛选。</analysis><plan>{plan_json}</plan>")

    supervisor = DynamicSupervisor(llm_caller=fake_llm)
    q = "核查疑似串通开药并排除肿瘤住院记录"
    plan = await plan_execution_hybrid(q, supervisor=supervisor)
    assert plan.tier == ExecutionTier.L2_MULTI_AGENT
    assert plan.planner_source == "llm_supervisor"
    assert plan.requires_graph is True
    assert plan.requires_policy_review is True
    assert len(plan.subtasks) == 4

    async def leaked_llm(role, messages, **kwargs):
        return AIMessage(content="Let me analyze this medical audit query step by step before answering.")

    leaked_plan = await plan_execution_hybrid(q, supervisor=DynamicSupervisor(llm_caller=leaked_llm))
    assert leaked_plan.tier == ExecutionTier.L1_SOLO_SQL
    assert leaked_plan.planner_source == "fallback"
    assert has_english_draft_leakage("Let me analyze the query") is True


@pytest.mark.asyncio
async def test_plan_execution_hybrid_skips_llm_on_routine_query():
    called = False

    async def never_called(**kwargs):
        nonlocal called
        called = True
        return AIMessage(content="")

    plan = await plan_execution_hybrid(
        "查询上月骨科住院违规总笔数",
        supervisor=DynamicSupervisor(llm_caller=never_called),
    )
    assert called is False
    assert plan.tier == ExecutionTier.L1_SOLO_SQL
    assert plan.planner_source == "rule"


@pytest.mark.asyncio
async def test_policy_reviewer_xml_revise_and_guardrails():
    async def revise_llm(role, messages, tools=None, **kwargs):
        return AIMessage(
            content=(
                "<analysis>初筛明细包含恶性肿瘤特病病例，建议剔除后重算。</analysis>"
                "<verdict>REVISE</verdict>"
                "<risk_level>中</risk_level>"
                "<exclusion_criteria>main_diag_name NOT LIKE '%恶性肿瘤%'</exclusion_criteria>"
            )
        )

    art_with_rows = SQLAuditArtifact(
        subtask_id="primary_sql",
        focus_title="激素用药排查",
        sql_query="SELECT 1",
        raw_data='[{"cnt": 10}]',
        row_count=10,
        total_amount=2000.0,
        validated=True,
    )
    reviewer = PolicyReviewerSubagent(llm_caller=revise_llm)

    verdict = await reviewer.review("排查异常用药", [art_with_rows], revision_round=0, allow_revision=True)
    assert verdict.verdict == "REVISE"
    assert verdict.revision_directive is not None
    assert "恶性肿瘤" in verdict.revision_directive.exclusion_criteria

    locked = await reviewer.review("排查异常用药", [art_with_rows], revision_round=1, allow_revision=False)
    assert locked.verdict == "PASS"
    assert locked.revision_directive is None

    empty_art = art_with_rows.model_copy(update={"row_count": 0, "total_amount": 0.0, "raw_data": "[]"})
    zero_verdict = await reviewer.review("排查异常用药", [empty_art], revision_round=0, allow_revision=True)
    assert zero_verdict.verdict == "PASS"


@pytest.mark.asyncio
async def test_hub_executes_bounded_revision_loop_and_keeps_temp_table_alive(monkeypatch):
    dropped = []
    monkeypatch.setattr(
        "domains.hsa.skills.federated.federated_sideload_buffer.federated_sideload_buffer.drop_temp_table",
        lambda tbl: dropped.append(tbl) or True,
    )

    mock_graph = AsyncMock()
    mock_graph.investigate.return_value = GraphClueArtifact(
        succeeded=True, temp_table="fqz_temp_sl_rev01", entity_count=5
    )

    captured_directives = []

    async def fake_coder(isolated_state, config):
        q = isolated_state["current_turn_query"]
        captured_directives.append((isolated_state["session_id"], q))
        assert dropped == []
        if "恶性肿瘤" in q:
            return {
                "sql_query": "SELECT * FROM fqz_fymx_test WHERE main_diag NOT LIKE '%恶性肿瘤%'",
                "raw_data": json.dumps([{"psn_no": "P1", "medfee_sumamt": 1200.0}], ensure_ascii=False),
                "sql_validated": True,
            }
        return {
            "sql_query": "SELECT * FROM fqz_fymx_test",
            "raw_data": json.dumps(
                [{"psn_no": "P1", "medfee_sumamt": 1200.0}, {"psn_no": "P2", "medfee_sumamt": 1800.0}],
                ensure_ascii=False,
            ),
            "sql_validated": True,
        }

    review_calls = []

    async def fake_review(user_q, sql_artifacts, config=None, revision_round=0, allow_revision=True):
        review_calls.append((len(sql_artifacts), sum(a.row_count for a in sql_artifacts), revision_round, allow_revision))
        assert dropped == []
        return ReviewVerdictArtifact(
            exemption_notes="需剔除肿瘤特病记录" if revision_round == 0 else "已剔除合规特病，确认违规。",
            risk_level="高",
            adjusted_summary="已复核。",
            verdict="REVISE",
            revision_directive=RevisionDirective(
                target_subtask_ids=["s_main"],
                exclusion_criteria="main_diag NOT LIKE '%恶性肿瘤%'",
                reason="肿瘤特病豁免",
            ),
            revision_round=revision_round,
        )

    mock_policy = AsyncMock()
    mock_policy.review.side_effect = fake_review

    plan = OrchestrationPlan(
        tier=ExecutionTier.L2_MULTI_AGENT,
        requires_graph=True,
        requires_policy_review=True,
        max_review_rounds=1,
        subtasks=[SubTaskSpec(subtask_id="s_main", focus_title="团伙药费核查", query_instruction="查团伙开药")],
        reason="L2 测试",
    )
    hub = MultiAgentHubOrchestrator(
        graph_agent=mock_graph,
        sql_agent=SQLAuditorSubagent(coder_executor=fake_coder),
        policy_agent=mock_policy,
    )
    patch_res = await hub.execute_hub(
        {
            "session_id": "sess-rev-loop",
            "current_turn_query": "查团伙开药并排除肿瘤",
            "metadata": {"execution_plan": plan.model_dump(mode="json")},
        }
    )

    assert len(review_calls) == 2
    assert review_calls[0] == (1, 2, 0, True)
    assert review_calls[1] == (1, 1, 1, False)
    assert len(captured_directives) == 2
    assert captured_directives[1][0].endswith(":r1")
    assert patch_res["evidence_row_count"] == 1
    assert "恶性肿瘤" in patch_res["sql_query"]
    assert "复核打回重算记录" in patch_res["messages"][0].content
    assert "3,000.00 → ¥1,200.00" in patch_res["messages"][0].content
    assert dropped == ["fqz_temp_sl_rev01"]


@pytest.mark.asyncio
async def test_hub_retains_original_artifact_if_revision_sql_fails():
    mock_graph = AsyncMock()
    mock_sql = AsyncMock()
    orig_art = SQLAuditArtifact(
        subtask_id="dim_1",
        focus_title="原维度",
        sql_query="SELECT 1",
        raw_data='[{"amt": 500}]',
        row_count=1,
        total_amount=500.0,
        validated=True,
    )
    failed_rev = SQLAuditArtifact(subtask_id="dim_1", focus_title="原维度", validated=False, error="SQL failed")
    mock_sql.run_parallel.side_effect = [[orig_art], [failed_rev]]

    mock_policy = AsyncMock()
    mock_policy.review.side_effect = [
        ReviewVerdictArtifact(
            verdict="REVISE",
            revision_directive=RevisionDirective(exclusion_criteria="amt > 100"),
        ),
        ReviewVerdictArtifact(verdict="PASS", adjusted_summary="保留原有效口径。"),
    ]

    plan = OrchestrationPlan(
        tier=ExecutionTier.L2_MULTI_AGENT,
        requires_policy_review=True,
        max_review_rounds=1,
        subtasks=[SubTaskSpec(subtask_id="dim_1", focus_title="原维度", query_instruction="查")],
    )
    hub = MultiAgentHubOrchestrator(graph_agent=mock_graph, sql_agent=mock_sql, policy_agent=mock_policy)
    res = await hub.execute_hub({"session_id": "s-fallback", "metadata": {"execution_plan": plan.model_dump(mode="json")}})
    assert res["sql_validated"] is True
    assert res["evidence_row_count"] == 1
