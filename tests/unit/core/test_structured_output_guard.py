"""
tests/unit/core/test_structured_output_guard.py
==============================================
Offline unit tests for StructuredOutputGuard and its DynamicSupervisor /
ConversationOrganizer integrations.
"""

from __future__ import annotations

import json
from typing import List

import pytest
from langchain_core.messages import AIMessage, HumanMessage
from pydantic import BaseModel, Field

from app.core.memory.conversation_organizer import _parse_llm_json
from app.core.protocol.structured_output_guard import (
    StructuredOutputGuard,
    StructuredOutputPolicy,
    extract_json_snippet,
    has_english_draft_leakage,
    parse_json_resilient,
)
from domains.hsa.multi_agent.contracts import ExecutionTier
from domains.hsa.multi_agent.dynamic_supervisor import DynamicSupervisor, plan_execution_hybrid


class _SampleContract(BaseModel):
    name: str
    count: int = Field(ge=1)
    tags: List[str] = Field(default_factory=list)


def test_extract_and_local_json_repair_handles_thoughts_and_trailing_comma():
    raw = (
        "<think>先在草稿里梳理字段</think>\n"
        "<plan>```json\n"
        '{"name": "骨科核查", "count": 3, "tags": ["高风险",],}\n'
        "```</plan>"
    )
    snippet = extract_json_snippet(raw, tag_name="plan")
    assert snippet is not None
    data, mode, err = parse_json_resilient(snippet, allow_json_repair=True)
    assert err is None
    assert mode == "repaired_local"
    assert data == {"name": "骨科核查", "count": 3, "tags": ["高风险"]}

    truncated = '<thought>thinking</thought>{"name": "耗材", "count": 2'
    trunc_snippet = extract_json_snippet(truncated)
    assert trunc_snippet is not None
    t_data, t_mode, t_err = parse_json_resilient(trunc_snippet, allow_json_repair=True)
    assert t_err is None
    assert t_mode == "repaired_local"
    assert t_data["name"] == "耗材"


def test_has_english_draft_leakage_flags_english_only_output():
    assert has_english_draft_leakage("Let me analyze this medical audit query carefully.") is True
    assert has_english_draft_leakage("请输出骨科高值耗材异常排查结论。") is False


@pytest.mark.asyncio
async def test_parse_or_repair_recovers_validation_error_in_one_llm_retry():
    guard = StructuredOutputGuard()
    calls: List[str] = []

    async def fake_repair(prompt: str) -> AIMessage:
        calls.append(prompt)
        return AIMessage(content='已按要求修正：{"name": "骨科耗材", "count": 5, "tags": ["重点"]}')

    res = await guard.parse_or_repair(
        raw_text='分析完成：{"name": "骨科耗材", "count": 0}',
        schema_cls=_SampleContract,
        policy=StructuredOutputPolicy(max_repair_retries=1),
        repair_caller=fake_repair,
    )
    assert len(calls) == 1
    assert "count" in calls[0]
    assert res.source == "repaired_llm"
    assert res.attempts == 2
    assert res.value is not None and res.value.count == 5


@pytest.mark.asyncio
async def test_parse_or_repair_invokes_fallback_when_retries_exhausted():
    guard = StructuredOutputGuard()
    attempts = 0

    async def broken_repair(prompt: str) -> str:
        nonlocal attempts
        attempts += 1
        return "依然没有合法结构体，仅中文说明。"

    res = await guard.parse_or_repair(
        raw_text='中文响应但缺字段：{"tags": ["a"]}',
        schema_cls=_SampleContract,
        policy=StructuredOutputPolicy(max_repair_retries=1),
        repair_caller=broken_repair,
        fallback_fn=lambda errs: _SampleContract(name="兜底", count=1, tags=list(errs[:1])),
    )
    assert attempts == 1
    assert res.source == "fallback"
    assert res.attempts == 2
    assert res.value is not None and res.value.name == "兜底"
    assert len(res.validation_errors) >= 1


@pytest.mark.asyncio
async def test_invoke_native_or_guarded_native_and_fallback():
    class _NativeOK:
        def with_structured_output(self, schema_cls):
            class _Wrapped:
                async def ainvoke(self, msgs):
                    return _SampleContract(name="原生结构化", count=2)

            return _Wrapped()

    guard = StructuredOutputGuard()
    pol = StructuredOutputPolicy(prefer_native_schema=True, max_repair_retries=1)
    ok_res = await guard.invoke_native_or_guarded(
        llm=_NativeOK(),
        messages=[HumanMessage(content="测试")],
        schema_cls=_SampleContract,
        policy=pol,
    )
    assert ok_res.source == "native"
    assert ok_res.value is not None and ok_res.value.name == "原生结构化"

    class _NativeFailTextFallback:
        def with_structured_output(self, schema_cls):
            class _Wrapped:
                async def ainvoke(self, msgs):
                    raise RuntimeError("unsupported response_format")

            return _Wrapped()

        async def ainvoke(self, msgs):
            return AIMessage(content='退回文本解析：{"name": "降级成功", "count": 4}')

    fb_res = await guard.invoke_native_or_guarded(
        llm=_NativeFailTextFallback(),
        messages=[HumanMessage(content="测试")],
        schema_cls=_SampleContract,
        policy=pol,
    )
    assert fb_res.source == "parsed"
    assert fb_res.value is not None and fb_res.value.name == "降级成功"
    assert any("native schema error" in err for err in fb_res.validation_errors)


@pytest.mark.asyncio
async def test_dynamic_supervisor_repairs_broken_json_and_falls_back_on_double_failure():
    calls = 0

    async def repairable_llm(role, messages, **kwargs):
        nonlocal calls
        calls += 1
        if calls == 1:
            return AIMessage(content="<analysis>缺失关键枚举</analysis><plan>{bad_json</plan>")
        plan_json = json.dumps(
            {
                "tier": "L2_MULTI_AGENT",
                "requires_graph": False,
                "requires_policy_review": True,
                "reason": "修复后调度",
                "subtasks": [{"subtask_id": "d1", "focus_title": "瘤特病剔除", "query_instruction": "核查"}],
            },
            ensure_ascii=False,
        )
        return AIMessage(content=f"<analysis>已按中文规范修正。</analysis><plan>{plan_json}</plan>")

    q = "核查男性患者开具特定激素药品的明细并排除肿瘤治疗记录"
    plan = await plan_execution_hybrid(q, supervisor=DynamicSupervisor(llm_caller=repairable_llm))
    assert calls == 2
    assert plan.tier == ExecutionTier.L2_MULTI_AGENT
    assert plan.planner_source == "llm_supervisor"
    assert plan.requires_policy_review is True

    async def always_bad_llm(role, messages, **kwargs):
        return AIMessage(content="无法输出标签，仅有中文说明。")

    fallback_plan = await plan_execution_hybrid(q, supervisor=DynamicSupervisor(llm_caller=always_bad_llm))
    assert fallback_plan.tier == ExecutionTier.L1_SOLO_SQL
    assert fallback_plan.planner_source == "fallback"


def test_conversation_organizer_parse_llm_json_compatibility():
    raw = '<thought>内部推理</thought>{"topics": [{"title": "高值耗材", "turn_indices": [0],}], "noise_turns": []}'
    parsed = _parse_llm_json(raw)
    assert parsed is not None
    assert parsed["topics"][0]["title"] == "高值耗材"
