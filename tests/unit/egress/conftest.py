"""
tests/unit/egress/conftest.py — 出口门禁守卫测试的共享夹具

以打桩的图执行器驱动真实协调器：零 LLM、零网络、零落盘。
样本取自真实事故截图（英文思维链草稿 + 物理表/字段名），新增泄漏形态时在此追加。
"""

from __future__ import annotations

from contextlib import nullcontext
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from fastapi import Request
from langchain_core.messages import AIMessageChunk

# 截图中真实出现过的模型思维链片段
REASONING_LEAK = (
    "User wants: patients who repeatedly obtain the same chronic disease drug, "
    "top 10 by fund pay amount, listing number of institutions, purchase frequency, fund pay amount.\n\n"
    "Physically: fqz_fymx_test has hil_cnt_det_item_fee_sumamt_fix, med_type, setl_time (needs conversion). "
    "No insutype issue. fund_pay_sumamt - physically fields: fqz_f only.\n\n"
    "Approach: identify chronic-disease drugs by keyword matching, that's enumeration. "
    "Design: aggregate per person; countDistinct as purchase freq, sum(cnt); min/max span. "
    "Thresholds user didn't give explicit numbers - vague; use baseline strategy."
)

IDENTIFIERS = (
    "fqz_fymx_test", "fqz_gz_jz", "fqz_all_yy_yd_1", "med_type", "setl_time", "fund_pay_sumamt",
    "cnt_det_item_fee_sumamt_fix", "psn_no", "fixmedins_code", "medfee_sumamt", "t_audit_task",
)


def audit_events(
    report_pieces,
    *,
    reasoning_pieces=None,
    tool_output="psn_no=33010219900101001X setl_time=2026-01-01 08:00:00",
):
    """一次典型审计推演的事件流：思维链、中间节点、工具出入参、未登记节点、交付节点。"""
    events = [{"event": "on_chain_start", "name": "Audit-Chat", "run_id": "root-run-1", "metadata": {}, "data": {}}]
    for piece in reasoning_pieces or [REASONING_LEAK]:
        events.append({
            "event": "on_chat_model_stream", "name": "planner_llm", "metadata": {"langgraph_node": "PLANNER"},
            "data": {"chunk": AIMessageChunk(content="", additional_kwargs={"reasoning_content": piece})},
        })
    events += [
        {
            "event": "on_chat_model_stream", "name": "aligner_llm", "metadata": {"langgraph_node": "ALIGNER"},
            "data": {"chunk": AIMessageChunk(content=[
                {"type": "text", "text": "{\"rewritten_question\": \"x\", \"financial_metric\": \"fund_pay_sumamt\"}"},
                {"type": "thinking", "thinking": "zzz_shadow_draft"},
            ])},
        },
        {"event": "on_chain_start", "name": "DATA_EXPERT", "metadata": {"langgraph_node": "DATA_EXPERT"}, "data": {}},
        {
            "event": "on_tool_start", "name": "execute_audit_sql", "metadata": {"langgraph_node": "SQLEXEC"},
            "data": {"input": {"sql": "SELECT psn_no FROM fqz_fymx_test"}},
        },
        {"event": "on_tool_end", "name": "execute_audit_sql", "metadata": {"langgraph_node": "SQLEXEC"}, "data": {"output": tool_output}},
        {"event": "on_chain_start", "name": "UNREGISTERED_NEW_NODE", "metadata": {"langgraph_node": "UNREGISTERED_NEW_NODE"}, "data": {}},
        {
            "event": "on_chat_model_stream", "name": "m", "metadata": {"langgraph_node": "UNREGISTERED_NEW_NODE"},
            "data": {"chunk": AIMessageChunk(content="zzz_private_text_of_unregistered_node")},
        },
        {"event": "on_chain_start", "name": "REPORTER", "metadata": {"langgraph_node": "REPORTER"}, "data": {}},
    ]
    for piece in report_pieces:
        events.append({
            "event": "on_chat_model_stream", "name": "reporter_llm", "metadata": {"langgraph_node": "REPORTER"},
            "data": {"chunk": AIMessageChunk(content=piece)},
        })
    final = "".join(report_pieces)
    events += [
        {
            "event": "on_chat_model_end", "name": "reporter_llm", "metadata": {"langgraph_node": "REPORTER"},
            "data": {"output": SimpleNamespace(
                content=final,
                usage_metadata={"prompt_tokens": 1200, "completion_tokens": 300, "total_tokens": 1500},
            )},
        },
        {
            "event": "on_chain_end", "name": "REPORTER", "metadata": {"langgraph_node": "REPORTER"},
            "data": {"output": {"messages": [SimpleNamespace(content=final)]}},
        },
    ]
    return events


class StreamRun(SimpleNamespace):
    """一次协调器运行的结果：下发全文、落盘正文、受众。"""

    text: str
    saved: list


@pytest.fixture
def corpus():
    """泄露样本库与事件流构造器。"""
    return SimpleNamespace(reasoning=REASONING_LEAK, identifiers=IDENTIFIERS, events=audit_events)


@pytest.fixture
def run_audit_stream(monkeypatch):
    """执行审计流协调器（图执行器、Redis 锁、持久化全部打桩）。"""
    monkeypatch.delenv("ARGUS_ADMIN_TOKEN", raising=False)

    async def _run(
        events,
        *,
        client_host="203.0.113.9",
        headers=None,
        admin_token="",
        stream_format="legacy",
        title="排查异常结算",
        lock_acquired=True,
    ):
        from app.api.chat_stream_coordinator import ChatStreamCoordinator
        import domains.hsa.api.hsa_stream_coordinator  # noqa: F401

        executor = MagicMock()
        snapshot = MagicMock()
        snapshot.next, snapshot.values = [], {}
        executor.aget_state = AsyncMock(return_value=snapshot)

        async def fake_astream(*args, **kwargs):
            if isinstance(events, BaseException):
                raise events
            for event in events:
                yield event

        executor.astream_events = fake_astream
        request = MagicMock(spec=Request)
        request.app.state.saver = None
        request.headers = dict(headers or {})
        request.query_params = {}
        request.client = SimpleNamespace(host=client_host)
        monkeypatch.setenv("ARGUS_ADMIN_TOKEN", admin_token)
        saved = []
        with (
            patch("domains.hsa.api.hsa_stream_coordinator.get_graph_executor", return_value=(executor, "deepseek-chat")),
            patch("domains.hsa.api.hsa_stream_coordinator.redis_manager.dist_lock", side_effect=lambda *a, **k: nullcontext(lock_acquired)),
            patch("domains.hsa.api.hsa_stream_coordinator.usage_tracker.record_failure"),
            patch("app.core.memory.history.HistoryManager.get_history", return_value=[]),
            patch("app.core.memory.history.HistoryManager.save_turn", side_effect=lambda s, m, a: saved.append(a)),
            patch("app.core.memory.history.HistoryManager.dump_debug_history"),
            patch(
                "domains.hsa.api.hsa_stream_coordinator._record_session_and_schedule_title",
                return_value={"title": title, "title_source": "fallback"},
            ),
        ):
            chunks = []
            async for chunk in ChatStreamCoordinator().coordinate_stream(
                request=request,
                background_tasks=MagicMock(),
                session_id="egress-sess",
                model_id="audit",
                message="排查异常结算",
                stream_format=stream_format,
            ):
                chunks.append(chunk)
        return StreamRun(text="".join(chunks), saved=saved)

    return _run
