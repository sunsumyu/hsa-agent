"""Unit tests for HumanGate integration in HSA and Legal LangGraph HITL nodes."""

from __future__ import annotations

import time
from typing import Any

import pytest

from app.api.egress.contracts import Audience
from app.core.context.context import principal_context
from app.core.governance.human_gate import ApprovalPromptPayload, human_gate
from app.core.governance.principal import Principal


@pytest.mark.asyncio
async def test_legal_human_evidence_node_timeout_marks_timed_out(monkeypatch: pytest.MonkeyPatch):
    from domains.legal import graph as legal_graph

    captured: dict[str, Any] = {}

    def fake_interrupt(payload: Any) -> str:
        captured["payload"] = payload
        return "已补充借条原件"

    def fake_build_payload(action_id: str, risk_reason: str, summary: str) -> ApprovalPromptPayload:
        return ApprovalPromptPayload(
            action_id=action_id,
            risk_reason=risk_reason,
            summary=summary,
            min_role="senior",
            created_at=time.time() - 600,
            expires_at=time.time() - 10,
        )

    monkeypatch.setattr(legal_graph, "interrupt", fake_interrupt)
    monkeypatch.setattr(human_gate, "build_graph_payload", fake_build_payload)

    senior = Principal("u_sr", "senior", "t1", Audience.END_USER, "jwt")
    token = principal_context.set(senior)
    try:
        res = await legal_graph.human_evidence_node(
            {
                "metadata": {"user_question": "民间借贷纠纷"},
                "missing_evidence": ["借条原件"],
                "error_log": "缺少关键书面凭证",
            }
        )
    finally:
        principal_context.reset(token)

    assert captured["payload"]["action_id"] == "legal_missing_evidence"
    assert res["current_step"] == "HUMAN_TIMED_OUT"
    assert res["is_awaiting_human"] is False
    assert res["metadata"]["hitl_bypassed"] is False


@pytest.mark.asyncio
async def test_legal_human_evidence_node_rejection_and_role_check(monkeypatch: pytest.MonkeyPatch):
    from domains.legal import graph as legal_graph

    # 1. Explicit rejection by senior
    monkeypatch.setattr(legal_graph, "interrupt", lambda payload: "reject")
    senior = Principal("u_sr", "senior", "t1", Audience.END_USER, "jwt")
    token = principal_context.set(senior)
    try:
        res_reject = await legal_graph.human_evidence_node(
            {
                "metadata": {"user_question": "民间借贷纠纷"},
                "missing_evidence": ["借条原件"],
                "error_log": "缺少关键书面凭证",
            }
        )
    finally:
        principal_context.reset(token)

    assert res_reject["current_step"] == "HUMAN_REJECTED"
    assert res_reject["metadata"]["hitl_bypassed"] is False

    # 2. Insufficient role (junior cannot approve senior-gated node)
    monkeypatch.setattr(legal_graph, "interrupt", lambda payload: "approve")
    junior = Principal("u_jr", "junior", "t1", Audience.END_USER, "jwt")
    token_jr = principal_context.set(junior)
    try:
        res_jr = await legal_graph.human_evidence_node(
            {
                "metadata": {"user_question": "民间借贷纠纷"},
                "missing_evidence": ["借条原件"],
                "error_log": "缺少关键书面凭证",
            }
        )
    finally:
        principal_context.reset(token_jr)

    assert res_jr["current_step"] == "HUMAN_REJECTED"
    assert res_jr["metadata"]["hitl_bypassed"] is False


@pytest.mark.asyncio
async def test_legal_human_evidence_node_preserves_skip_and_supplement(monkeypatch: pytest.MonkeyPatch):
    from domains.legal import graph as legal_graph

    senior = Principal("u_sr", "senior", "t1", Audience.END_USER, "jwt")

    # 1. Skip hint -> HUMAN_SKIPPED
    monkeypatch.setattr(legal_graph, "interrupt", lambda payload: "跳过，直接评判")
    token = principal_context.set(senior)
    try:
        res_skip = await legal_graph.human_evidence_node(
            {
                "metadata": {"user_question": "民间借贷纠纷"},
                "missing_evidence": ["借条原件"],
                "error_log": "缺少关键书面凭证",
            }
        )
    finally:
        principal_context.reset(token)

    assert res_skip["current_step"] == "HUMAN_SKIPPED"
    assert res_skip["metadata"]["hitl_bypassed"] is True

    # 2. Normal evidence supplement -> HUMAN_RESUMED
    monkeypatch.setattr(legal_graph, "interrupt", lambda payload: "已补充借条原件及银行流水")
    token2 = principal_context.set(senior)
    try:
        res_supp = await legal_graph.human_evidence_node(
            {
                "metadata": {"user_question": "民间借贷纠纷"},
                "missing_evidence": ["借条原件"],
                "error_log": "缺少关键书面凭证",
            }
        )
    finally:
        principal_context.reset(token2)

    assert res_supp["current_step"] == "HUMAN_RESUMED"
    assert res_supp["metadata"]["hitl_bypassed"] is False
    assert "已补充借条原件及银行流水" in res_supp["metadata"]["user_question"]


@pytest.mark.asyncio
async def test_hsa_human_approval_node_attaches_hitl_payload(monkeypatch: pytest.MonkeyPatch):
    from domains.hsa.orchestration import agent_graph

    submitted: list[tuple[str, dict[str, Any], str]] = []

    class _StubTaskPool:
        def submit_task(self, thread_id: str, state: dict[str, Any], handoff_summary: str) -> None:
            submitted.append((thread_id, state, handoff_summary))

    monkeypatch.setattr(agent_graph, "task_pool", _StubTaskPool())

    state = {
        "metadata": {"user_question": "查询某医院违规结算总额", "risk_score": 0.95},
        "audit_findings": ["存在无指征检查 12 条"],
        "error_log": "触发高危跨期报销红线",
    }
    config = {"configurable": {"thread_id": "hsa-hitl-test-001"}}

    patch = await agent_graph.human_approval_node(state, config)

    assert patch["is_awaiting_human"] is True
    assert patch["next_step"] == "AWAITING_REVISION"
    assert "hitl_handoff" in patch["metadata"]
    assert "hitl_payload" in patch["metadata"]

    hitl_payload = patch["metadata"]["hitl_payload"]
    assert hitl_payload["action_id"] == "hsa_high_risk_audit"
    assert hitl_payload["min_role"] == "senior"
    assert hitl_payload["expires_at"] > hitl_payload["created_at"]
    assert len(submitted) == 1
    assert submitted[0][0] == "hsa-hitl-test-001"
