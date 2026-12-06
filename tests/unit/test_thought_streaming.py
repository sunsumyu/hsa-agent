"""Unit tests for LLM thought streaming through the egress gate."""

import pytest
from langchain_core.messages import AIMessageChunk, HumanMessage
from langchain_core.outputs import ChatGenerationChunk

from app.api.chat_stream_coordinator import _LangGraphEventTranslator, _StreamRenderState
from app.api.egress import ContentClass, EgressGate, Transport
from app.api.egress.contracts import Audience
from app.api.events.sse_contract import SSEEventType
from app.infra.enriched_llm import ResilientChatModel
from app.skills.security.protocol_filter import sanitize_thought


@pytest.mark.unit
def test_sanitize_thought_masks_tech_stack_and_sql_artifacts():
    raw = (
        "我需要先检查 ClickHouse 表 fqz_gz_jzsj_all_ql 中的 psn_no 字段，"
        "然后用 SELECT psn_no FROM fqz_gz_jzsj_all_ql 写出 SQL 并在 Neo4j 中关联。"
    )
    cleaned = sanitize_thought(raw)
    for forbidden in ("ClickHouse", "fqz_gz_jzsj_all_ql", "psn_no", "SELECT", "FROM", "SQL", "Neo4j"):
        assert forbidden not in cleaned
    assert "数据引擎" in cleaned
    assert "【业务稽核维度】" in cleaned


def _reasoning_event(text: str):
    return {
        "event": "on_chat_model_stream",
        "name": "EnrichedChatModel",
        "metadata": {"langgraph_node": "PLANNER"},
        "data": {"chunk": AIMessageChunk(content="", additional_kwargs={"reasoning_content": text})},
    }


def _render(audience: Audience, items):
    gate = EgressGate(audience=audience, transport=Transport.LEGACY_INBAND, domain="audit")
    return "".join(part for item in items for part in gate.render(item)) + "".join(gate.close()), gate


@pytest.mark.unit
def test_reasoning_is_classified_by_origin_and_never_reaches_end_user():
    """思维链按来源定级为 REASONING：不再依赖逐片正则脱敏，普通用户整条拦截。"""
    translator = _LangGraphEventTranslator(session_id="s1")
    state = _StreamRenderState()
    items = list(translator.translate(_reasoning_event("先分析 ClickHouse 表 fqz_fymx_test 中的参保人购药频次。"), state))

    assert [(item.cls, item.event) for item in items] == [(ContentClass.REASONING, SSEEventType.THOUGHT)]
    assert state.answer_raw_buffer == "", "推理永不进入交付正文缓冲"

    user_text, user_gate = _render(Audience.END_USER, items)
    assert user_text == "" and user_gate.dropped["reasoning"] == 1


@pytest.mark.unit
def test_admin_debug_tray_shows_reasoning_but_it_never_counts_as_answer():
    admin_text, gate = _render(Audience.ADMIN, list(
        _LangGraphEventTranslator(session_id="s1").translate(_reasoning_event("先分析 fqz_fymx_test 中的购药频次。"), _StreamRenderState())
    ))
    assert ":::thought" in admin_text and "**【正在拆解核查维度与方案...】**" in admin_text
    assert "PLANNER" not in admin_text, "内部节点名不出现在托盘标题里"
    assert "fqz_fymx_test" in admin_text, "管理员调试视图保留原文"
    assert gate.delivered_answer == "", "思维链永不计入交付正文（历史落盘只认交付正文）"


@pytest.mark.unit
def test_reasoning_identifiers_split_across_chunks_cannot_escape_for_end_user():
    """原始缺陷形态：标识符被流式切点拆开（fq + z_fymx + _test），逐片正则两段都不命中。"""
    translator = _LangGraphEventTranslator(session_id="s1")
    state = _StreamRenderState()
    items = []
    for piece in ("Physically: fq", "z_fymx", "_test has med_", "type"):
        items.extend(translator.translate(_reasoning_event(piece), state))
    assert len(items) == 4
    assert _render(Audience.END_USER, items)[0] == ""


@pytest.mark.unit
@pytest.mark.asyncio
async def test_enriched_chat_model_astream_yields_incremental_chunks():
    class FakeInner:
        streaming = True

        async def _astream(self, _messages, stop=None, run_manager=None, **_kwargs):
            for tok in ("正在", "分析", "数据"):
                yield ChatGenerationChunk(message=AIMessageChunk(content=tok))

    model = ResilientChatModel(inner_model=FakeInner(), endpoint_id="ep-test", model_name="test-m")
    chunks = []
    async for ch in model._astream([HumanMessage(content="hi")]):
        chunks.append(ch.text)

    assert chunks == ["正在", "分析", "数据"]
