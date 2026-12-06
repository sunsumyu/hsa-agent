"""[出口门禁守卫] 放行矩阵：受众 × 传输形态，逐类内容核对是否下发；以及事件定级状态机的定级正确性。"""

import re
from types import SimpleNamespace

import pytest
from langchain_core.messages import AIMessageChunk

from app.api.chat_event_translator import _LangGraphEventTranslator, _StreamRenderState
from app.api.egress import ContentClass, EgressGate, OutboundItem, Transport
from app.api.egress.normalize import normalize_model_chunk
from app.api.events.sse_contract import SSEEventType

BOTH_TRANSPORTS = [Transport.TYPED_SSE, Transport.LEGACY_INBAND]
ANSWER_RAW = "核查报告：SELECT 10 人，涉及 fqz_fymx_test。"
ANSWER_GATED = "核查报告：[审计逻辑] 10 人，涉及 【业务稽核维度】。"


def _items():
    return [
        OutboundItem(ContentClass.DIAGNOSTIC, SSEEventType.ENGINE, "deepseek-chat", "[[[ENGINE:deepseek-chat]]]"),
        OutboundItem.progress(
            {"node": "PLANNER", "display_name": "正在拆解核查维度与方案..."},
            "[[[STATUS:正在拆解核查维度与方案...]]]",
        ),
        OutboundItem.thought(ContentClass.REASONING, "正在拆解核查维度与方案...", "raw reasoning fqz_fymx_test"),
        OutboundItem.thought(ContentClass.NODE_INTERMEDIATE, "正在拆解核查维度与方案...", "raw intermediate"),
        OutboundItem(ContentClass.TOOL_IO, legacy="[[[SCHEMA:default.fqz_all_yy_yd_1:psn_no]]]"),
        OutboundItem(
            ContentClass.TELEMETRY, SSEEventType.RESOURCE, {"role": "PLANNER", "usage": {}}, "[[[RESOURCE:{'cost': 0.01}]]]"
        ),
        OutboundItem.answer(ANSWER_RAW),
        OutboundItem.title("s1", "排查异常结算"),
        OutboundItem.control(),
    ]


def _render(audience, transport, items):
    gate = EgressGate(audience=audience, transport=transport, domain="audit")
    text = "".join(part for item in items for part in gate.render(item)) + "".join(gate.close())
    return text, gate


def _sse_events(text):
    return re.findall(r"^event: (\w+)$", text, flags=re.MULTILINE)


@pytest.mark.parametrize("transport", BOTH_TRANSPORTS)
def test_end_user_receives_only_stage_status_and_gated_answer(transport):
    from app.api.egress.contracts import Audience

    text, gate = _render(Audience.END_USER, transport, _items())
    if transport is Transport.LEGACY_INBAND:
        assert text == "[[[STATUS:正在拆解核查维度与方案...]]]" + ANSWER_GATED
    else:
        assert _sse_events(text) == ["status", "message", "session_title", "done"]
    assert gate.delivered_answer == ANSWER_GATED
    assert dict(gate.dropped) == {
        "diagnostic": 1, "reasoning": 1, "node_intermediate": 1, "tool_io": 1, "telemetry": 1,
    }
    for internal in ("fqz_fymx_test", "raw reasoning", "raw intermediate", "SCHEMA", "RESOURCE", "ENGINE", "SELECT"):
        assert internal not in text


@pytest.mark.parametrize("transport", BOTH_TRANSPORTS)
def test_admin_receives_the_full_debug_stream(transport):
    from app.api.egress.contracts import Audience

    text, gate = _render(Audience.ADMIN, transport, _items())
    assert not gate.dropped
    if transport is Transport.LEGACY_INBAND:
        assert text == (
            "[[[ENGINE:deepseek-chat]]][[[STATUS:正在拆解核查维度与方案...]]]\n:::thought\n"
            "**【正在拆解核查维度与方案...】**\nraw reasoning fqz_fymx_testraw intermediate\n:::\n\n"
            "[[[SCHEMA:default.fqz_all_yy_yd_1:psn_no]]][[[RESOURCE:{'cost': 0.01}]]]" + ANSWER_GATED
        )
    else:
        assert _sse_events(text) == ["engine", "status", "thought", "thought", "resource", "message", "session_title", "done"]
        assert "raw reasoning fqz_fymx_test" in text
    # 管理员能看原始思维链，但交付正文同样过整文门禁
    assert ANSWER_RAW not in text and ANSWER_GATED in text


def test_answer_is_always_gated_whole_even_for_admin():
    """交付正文对管理员也做整文门禁：报告中的物理标识符与 SQL 不得外泄。"""
    text, _ = _render(__import__("app.api.egress.contracts", fromlist=["Audience"]).Audience.ADMIN, Transport.LEGACY_INBAND, [OutboundItem.answer(ANSWER_RAW)])
    assert text == ANSWER_GATED


def test_mislabeled_item_is_rejected_even_for_admin():
    """给思维链贴「阶段状态」标签绕不过去：级别与事件类型不匹配即拦截。"""
    sneaky = OutboundItem(ContentClass.PROGRESS, SSEEventType.THOUGHT, {"node": "x", "text": "sneaky"}, "sneaky")
    for audience in ("END_USER", "ADMIN"):
        from app.api.egress.contracts import Audience

        text, gate = _render(Audience[audience], Transport.LEGACY_INBAND, [sneaky])
        assert text == "" and gate.dropped["invalid"] == 1


def test_diagnostic_with_user_alt_swaps_payload_for_end_user():
    from app.api.egress.contracts import Audience

    failure = OutboundItem(
        ContentClass.DIAGNOSTIC,
        SSEEventType.ERROR,
        {"error": "Connection refused clickhouse:8123 for fqz_fymx_test", "run_id": "r-1"},
        user_alt="当前智能稽核服务暂时不可用，请稍后重试。",
    )
    user_text, _ = _render(Audience.END_USER, Transport.TYPED_SSE, [failure])
    assert "event: error" in user_text and "run_id" in user_text
    assert "clickhouse" not in user_text and "fqz_fymx_test" not in user_text
    admin_text, _ = _render(Audience.ADMIN, Transport.TYPED_SSE, [failure])
    assert "clickhouse:8123" in admin_text

    notice = OutboundItem(ContentClass.DIAGNOSTIC, SSEEventType.MESSAGE, "detail", "detail", user_alt="generic notice")
    assert _render(Audience.END_USER, Transport.LEGACY_INBAND, [notice])[0] == "generic notice"
    assert _render(Audience.ADMIN, Transport.LEGACY_INBAND, [notice])[0] == "detail"
    # 诊断信息永不计入交付正文（历史落盘只认 delivered_answer）
    assert _render(Audience.ADMIN, Transport.LEGACY_INBAND, [notice])[1].delivered_answer == ""


def test_session_title_is_filtered():
    from app.api.egress.contracts import Audience

    text, _ = _render(Audience.END_USER, Transport.TYPED_SSE, [OutboundItem.title("s1", "排查 fqz_fymx_test 异常")])
    assert "fqz_fymx_test" not in text and "【业务稽核维度】" in text


def test_legal_json_transport_and_domain_profile():
    """法律域只剥离协议标签：自然语言（from、文件名）保持原貌。"""
    from app.api.egress.contracts import Audience

    gate = EgressGate(audience=Audience.END_USER, transport=Transport.LEGAL_JSON, domain="legal")
    payload = {"node": "PLANNER", "summary": "data from loan_contract_2024.pdf [[[[SQL: SELECT 1]]]]"}
    text = "".join(gate.render(OutboundItem(ContentClass.ANSWER, data=payload)))
    assert text.startswith("data: {") and "data from loan_contract_2024.pdf" in text
    assert "SELECT" not in text and "[[[" not in text
    assert "".join(gate.render(OutboundItem.control())) == "data: [DONE]\n\n"
    assert "".join(gate.render(OutboundItem(ContentClass.TELEMETRY, data={"prompt": 1}))) == ""


# ── 事件定级状态机 ─────────────────────────────────────────────
def _translate(events, *, include_tool_io=False):
    translator = _LangGraphEventTranslator("s1", include_tool_io=include_tool_io)
    state = _StreamRenderState()
    return [item for event in events for item in translator.translate(event, state)], state


def _stream_event(node, chunk):
    return {"event": "on_chat_model_stream", "name": "m", "metadata": {"langgraph_node": node}, "data": {"chunk": chunk}}


def test_reasoning_blocks_inside_content_are_never_treated_as_answer():
    """content 列表里的 thinking 块此前会被并入交付正文；现在一律分离为 REASONING。"""
    chunk = AIMessageChunk(content=[
        {"type": "thinking", "thinking": "secret draft"},
        {"type": "text", "text": "report body"},
    ])
    items, state = _translate([
        {"event": "on_chain_start", "name": "REPORTER", "metadata": {"langgraph_node": "REPORTER"}, "data": {}},
        _stream_event("REPORTER", chunk),
    ])
    assert state.answer_raw_buffer == "report body"
    assert [(i.cls, i.data["text"]) for i in items if i.event is SSEEventType.THOUGHT] == [
        (ContentClass.REASONING, "secret draft"),
    ]
    normalized = normalize_model_chunk(AIMessageChunk(content="", additional_kwargs={"reasoning_content": "r"}))
    assert (normalized.reasoning, normalized.content) == ("r", "")
    # {"thought": ...} 形态的块只可能是推理，不得进入正文
    assert normalize_model_chunk(SimpleNamespace(content={"thought": "draft"})).content == ""
    assert normalize_model_chunk(SimpleNamespace(content={"thought": "draft"})).reasoning == "draft"
    # Anthropic / OpenAI 兼容格式把推理文本放在 type=thought 块的 text 键；列表内的裸字符串按原契约忽略
    typed = normalize_model_chunk(SimpleNamespace(content=[
        {"type": "thought", "text": "草稿"}, {"type": "text", "text": "正文"}, "裸字符串",
    ]))
    assert (typed.reasoning, typed.content) == ("草稿", "正文")


def test_deliverable_is_decided_by_event_origin_not_by_seen_chain_start():
    """流被中途订阅或重放时可能错过 REPORTER 的 chain_start：交付与否只看事件自带的节点来源。"""
    items, state = _translate([_stream_event("REPORTER", AIMessageChunk(content="正式核查结论"))])
    assert items == [] and state.answer_raw_buffer == "正式核查结论"
    # 不带节点来源的片段退回最近一次节点切换：PLANNER 之后的片段不是交付正文
    items, state = _translate([
        {"event": "on_chain_start", "name": "PLANNER", "metadata": {"langgraph_node": "PLANNER"}, "data": {}},
        {"event": "on_chat_model_stream", "name": "m", "metadata": {}, "data": {"chunk": AIMessageChunk(content="草稿")}},
    ])
    assert [(i.cls, i.data["text"]) for i in items if i.event is SSEEventType.THOUGHT] == [
        (ContentClass.NODE_INTERMEDIATE, "草稿")
    ]
    assert state.answer_raw_buffer == ""


def test_unknown_node_is_intermediate_and_emits_no_stage_status():
    items, _ = _translate([
        {"event": "on_chain_start", "name": "NEW_NODE", "metadata": {"langgraph_node": "NEW_NODE"}, "data": {}},
        _stream_event("NEW_NODE", AIMessageChunk(content="private text")),
    ])
    assert [(i.cls, i.event) for i in items] == [(ContentClass.NODE_INTERMEDIATE, SSEEventType.THOUGHT)]


def test_tool_io_is_not_even_constructed_outside_admin_view():
    tool_events = [
        {"event": "on_tool_start", "name": "execute_audit_sql", "metadata": {"langgraph_node": "SQLEXEC"},
         "data": {"input": {"sql": "SELECT psn_no FROM fqz_fymx_test"}}},
        {"event": "on_tool_end", "name": "execute_audit_sql", "metadata": {"langgraph_node": "SQLEXEC"},
         "data": {"output": "raw rows"}},
    ]
    items, _ = _translate(tool_events)
    assert items == []  # 普通用户视图下工具出入参根本不离开编排层
    admin_items, _ = _translate(tool_events, include_tool_io=True)
    assert {i.cls for i in admin_items} == {ContentClass.TOOL_IO}
    assert any(i.legacy and ":::sql_trace" in i.legacy for i in admin_items)


def test_schema_frames_from_node_status_are_classified_as_tool_io():
    items, _ = _translate([
        {"event": "on_chain_start", "name": "data_expert", "metadata": {"langgraph_node": "DATA_EXPERT"}, "data": {}},
    ])
    by_class = {i.cls: i for i in items}
    assert by_class[ContentClass.PROGRESS].event is SSEEventType.STATUS
    assert "SCHEMA" in by_class[ContentClass.TOOL_IO].legacy
