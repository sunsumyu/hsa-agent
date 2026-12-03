"""
tests/unit/memory/test_rolling_summary_and_slots.py
===================================================
Offline tests for partition_overflow, RollingContextCompactor,
WorkingMemorySlots serializability, PII masking, and ContextBuilder injection.
"""

from __future__ import annotations

import asyncio

import pytest
from langchain_core.messages import AIMessage, HumanMessage

from app.core.checkpointer import assert_state_serializable
from app.core.context.context_builder import ContextBuilder
from app.core.memory.message_sanitizer import partition_overflow, trim_overflow
from app.core.memory.rolling_summary import (
    RollingContextCompactor,
    VerifiedMetricSnapshot,
    WorkingMemorySlots,
)


def test_partition_overflow_matches_trim_overflow_and_evicts_middle():
    msgs = [HumanMessage(content=f"m-{i}") for i in range(10)]
    kept, evicted = partition_overflow(msgs, max_total=6, keep_head=2, keep_tail=3)
    assert kept == trim_overflow(msgs, max_total=6, keep_head=2, keep_tail=3)
    assert [m.content for m in kept] == ["m-0", "m-1", "m-7", "m-8", "m-9"]
    assert [m.content for m in evicted] == ["m-2", "m-3", "m-4", "m-5", "m-6"]


@pytest.mark.asyncio
async def test_rolling_compactor_noop_llm_and_heuristic_fallback_with_pii_masking():
    compactor = RollingContextCompactor(max_summary_chars=220)
    short_msgs = [HumanMessage(content="核查2024年1月至6月骨科耗材"), AIMessage(content="收到")]
    kept_short, noop_out = await compactor.compact_if_needed(short_msgs, max_total=6, keep_head=1, keep_tail=2)
    assert len(kept_short) == 2
    assert noop_out.mode == "noop"
    assert noop_out.evicted_messages_count == 0
    assert noop_out.working_slots.time_range == "2024年1月至6月"

    async def ok_llm(prompt: str) -> str:
        return "<think>draft</think>患者张三身份证 110101199001011234 手机 13812345678 在骨科核查中已完成初筛。"

    long_msgs = [
        HumanMessage(content="2024年1月至6月骨科专项核查"),
        AIMessage(content="已锁定机构"),
        HumanMessage(content="排除恶性肿瘤特病记录，患者手机号 13812345678"),
        AIMessage(content="已记录排除条件"),
        HumanMessage(content="展开第一家明细"),
        AIMessage(content="明细如下"),
    ]
    llm_compactor = RollingContextCompactor(llm_caller=ok_llm, max_summary_chars=220)
    kept_llm, llm_out = await llm_compactor.compact_if_needed(long_msgs, max_total=4, keep_head=1, keep_tail=2)
    assert len(kept_llm) == 3
    assert llm_out.mode == "llm"
    assert llm_out.evicted_messages_count == 3
    assert "110101199001011234" not in llm_out.rolling_summary
    assert "13812345678" not in llm_out.rolling_summary
    assert "<think>" not in llm_out.rolling_summary
    assert any("恶性肿瘤" in ex for ex in llm_out.working_slots.confirmed_exclusions)

    async def slow_llm(prompt: str) -> str:
        await asyncio.sleep(0.2)
        return "too late"

    fb_compactor = RollingContextCompactor(llm_caller=slow_llm, max_summary_chars=180)
    _, fb_out = await fb_compactor.compact_if_needed(
        long_msgs,
        previous_summary="上一阶段确认范围",
        max_total=4,
        keep_head=1,
        keep_tail=2,
        timeout_seconds=0.02,
    )
    assert fb_out.mode == "heuristic_fallback"
    assert len(fb_out.rolling_summary) <= 180
    assert "13812345678" not in fb_out.rolling_summary


def test_working_memory_slots_serializable_and_preserves_deterministic_metrics():
    slots = WorkingMemorySlots(
        active_domain="audit",
        time_range="2024年1月至6月",
        target_entities=["第一人民医院"],
        confirmed_exclusions=["恶性肿瘤特病"],
        verified_metrics=[
            VerifiedMetricSnapshot(label="高值耗材违规", record_count=12, total_amount=3600.0)
        ],
    )
    ok, err = assert_state_serializable({"working_slots": slots.model_dump(mode="json")})
    assert ok is True and err is None

    merged = slots.merge_deterministic(
        verified_metrics=[VerifiedMetricSnapshot(label="高值耗材违规", record_count=10, total_amount=2800.0)],
        open_questions=["待复核急诊病例"],
    )
    assert len(merged.verified_metrics) == 1
    assert merged.verified_metrics[0].record_count == 10
    assert merged.verified_metrics[0].source == "deterministic_reconciliation"
    xml = merged.render_xml(rolling_summary="前两轮已完成初筛")
    assert "<working_memory_context>" in xml
    assert "2024年1月至6月" in xml
    assert "高值耗材违规: 10笔 / ¥2,800.00" in xml
    assert WorkingMemorySlots().render_xml("") == ""


def test_context_builder_injects_working_memory_only_when_present():
    builder = ContextBuilder()
    empty_packets = builder._gather_working_memory_packets({})
    assert empty_packets == []

    slots = WorkingMemorySlots(
        time_range="2025年第一季度",
        confirmed_exclusions=["急诊抢救"],
        verified_metrics=[VerifiedMetricSnapshot(label="骨科", record_count=3, total_amount=900.0)],
    )
    packets = builder._gather_working_memory_packets(
        {
            "working_slots": slots.model_dump(mode="json"),
            "rolling_summary": "已完成初筛排除",
        }
    )
    assert len(packets) == 1
    assert packets[0].metadata["type"] == "working_memory"
    assert packets[0].metadata["priority"] == "high"
    assert packets[0].relevance_score == 1.0
    assert "<working_memory_context>" in packets[0].content
    assert "急诊抢救" in packets[0].content
