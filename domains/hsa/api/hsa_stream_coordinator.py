"""
domains/hsa/api/hsa_stream_coordinator.py
=========================================
HSA (医保合规审计) 流式推演协调器。
从原 app/api/chat_stream_coordinator.py 剥离而来，仅负责医保审计多智能体图谱的
流式推演、挂起恢复、人工复核卡片与故障自愈，通过底座 EgressGate 输出。
"""

from __future__ import annotations

import time
from typing import AsyncGenerator, Iterator, Optional, Tuple

from fastapi import BackgroundTasks, Request
from langchain_core.messages import HumanMessage
from loguru import logger

from app.api.chat_event_translator import _LangGraphEventTranslator, _StreamRenderState
from app.api.chat_stream import classify_and_render_error, render_human_review_card
from app.api.egress import ContentClass, EgressGate, OutboundItem, Transport, resolve_audience
from app.api.stream_watchdog import iter_events_with_watchdog
from app.api.egress.contracts import Audience
from app.api.egress.legacy import status_frame
from app.api.events.sse_contract import SSEEventType
from app.api.stream_protocol_renderer import (
    build_engine_header_items as _build_engine_header_items,
    build_in_flight_rejection_items as _build_in_flight_rejection_items,
)
from app.core.evaluation.telemetry import record_stream_runtime_sample
from app.core.memory.history import history_manager
from app.core.memory.session_store import session_store
from app.core.observability import get_callbacks
from app.infra.model_manager import model_manager
from app.infra.redis_client import redis_manager
from app.infra.usage_tracker import usage_tracker
from domains.hsa.orchestration.agent_graph import get_graph_executor


def _is_temp_table_alive(table_name: str, client_getter: Optional[Any] = None) -> bool:
    """Check whether a checkpointed ClickHouse temp_table still exists before resuming."""
    import re

    tbl = str(table_name or "").strip()
    if not tbl or not re.fullmatch(r"[a-zA-Z0-9_]+", tbl):
        return False
    try:
        from domains.hsa.infra.db_conn import get_clickhouse_client

        client = client_getter() if client_getter is not None else get_clickhouse_client()
        rows = client.query(f"EXISTS TABLE {tbl}")
        if isinstance(rows, list) and rows:
            first = rows[0]
            if isinstance(first, dict):
                return bool(next(iter(first.values()), 0))
            if isinstance(first, (list, tuple)):
                return bool(first[0])
            return bool(first)
        return False
    except Exception as exc:
        logger.debug(f"[ResumeGuard] 临时表存活校验跳过 ({tbl}): {exc}")
        return True


def _resolve_checkpointer(request: Optional[Request]):
    """DI 接缝：从 FastAPI app.state 解析 lifespan 注入的状态持久化层"""
    app_state = getattr(request, "app", None)
    saver = getattr(app_state, "state", None)
    return getattr(saver, "saver", None) if saver else None


def _open_gate(audience: Audience, is_sse: bool) -> EgressGate:
    return EgressGate(
        audience=audience,
        transport=Transport.TYPED_SSE if is_sse else Transport.LEGACY_INBAND,
        domain="audit",
    )


def _deliver(gate: EgressGate, state: _StreamRenderState, item: OutboundItem) -> Iterator[str]:
    """渲染一条出站条目，并同步已交付正文（历史持久化只认门禁放行后的文本）。"""
    yield from gate.render(item)
    state.ai_response_content = gate.delivered_answer


def _failure_packet_item(pkt: str) -> OutboundItem:
    stripped = pkt.lstrip()
    if stripped.startswith("[[[OUT_OF_TOKEN"):
        notice = "模型输出超出长度限制，本次回答可能不完整，请缩小问题范围后重试。"
        return OutboundItem.progress({"message": notice}, pkt)
    return OutboundItem.answer(pkt)


def _record_session_and_schedule_title(
    session_id: str,
    message: str,
    ai_reply: str,
    background_tasks: Optional[BackgroundTasks],
    user_id: Optional[str] = None,
):
    try:
        meta = session_store.record_turn(session_id, message, ai_reply, domain="audit", user_id=user_id)
        if meta.get("should_refine_title") and background_tasks is not None:
            background_tasks.add_task(
                session_store.refine_title_in_background, session_id, message, ai_reply, domain="audit"
            )
        return meta
    except Exception as exc:
        logger.warning(f"会话元数据记录失败 [Session: {session_id}]: {exc}")
        return None


class HSAStreamCoordinator:
    """HSA 医保审计流式推演协调器。"""

    async def coordinate_stream(
        self,
        *,
        request: Optional[Request],
        background_tasks: Optional[BackgroundTasks],
        session_id: str,
        model_id: Optional[str],
        message: str,
        is_sse: bool = False,
        user_id: Optional[str] = None,
        audience: Optional[Audience] = None,
    ) -> AsyncGenerator[str, None]:
        resolved_audience = audience if audience is not None else resolve_audience(request)
        effective_model_id = None if (model_id and model_id.lower() in ("audit", "audit-agent")) else model_id

        with redis_manager.dist_lock(f"session:in_flight:{session_id}", timeout=30) as acquired:
            if acquired is False:
                logger.warning(f"⚠️ [会话并发拦截] 会话 {session_id} 正在执行上一轮推演，拒绝并发请求。")
                gate = _open_gate(resolved_audience, is_sse)
                for item in _build_in_flight_rejection_items():
                    for pkt in gate.render(item):
                        yield pkt
                for pkt in gate.close():
                    yield pkt
                return

            executor, resolved_id = get_graph_executor(
                checkpointer=_resolve_checkpointer(request), model_id=effective_model_id
            )
            logger.info(f">>> [算力调配] 正在激活物理模型节点: {resolved_id}")
            history_manager.get_history(session_id, auto_recover=False)
            gate = _open_gate(resolved_audience, is_sse)
            for item in _build_engine_header_items(resolved_id):
                for pkt in gate.render(item):
                    yield pkt

            state = _StreamRenderState(model_id=resolved_id)
            translator = _LangGraphEventTranslator(session_id, include_tool_io=gate.is_admin)
            try:
                config, inputs, budget_warning = await self._prepare_run(executor, session_id, message, resolved_id)
                if budget_warning:
                    for pkt in gate.render(OutboundItem.progress({"warning": budget_warning}, budget_warning)):
                        yield pkt
                async for is_heartbeat, event in iter_events_with_watchdog(
                    executor.astream_events(inputs, config, version="v2"),
                    idle_timeout_s=90.0,
                    heartbeat_interval_s=15.0,
                ):
                    if is_heartbeat:
                        for pkt in gate.render(
                            OutboundItem.progress({"heartbeat": True, "message": "⏳ 正在深度推演中..."}, "⏳ 正在深度推演中...")
                        ):
                            yield pkt
                        continue
                    for item in translator.translate(event, state):
                        for pkt in _deliver(gate, state, item):
                            yield pkt
                async for packet in self._finalize_run(
                    executor,
                    config,
                    session_id,
                    message,
                    state,
                    gate,
                    is_sse=is_sse,
                    background_tasks=background_tasks,
                    user_id=user_id,
                ):
                    yield packet
                if is_sse:
                    for pkt in gate.render(OutboundItem.control()):
                        yield pkt
            except Exception as e:
                async for pkt in self._handle_stream_failure(
                    str(e), resolved_id, session_id, message, background_tasks, state, gate, is_sse=is_sse
                ):
                    yield pkt

    async def _prepare_run(
        self,
        executor,
        session_id: str,
        message: str,
        resolved_id: str,
    ) -> Tuple[dict, dict, Optional[str]]:
        config = {
            "configurable": {"thread_id": session_id},
            "recursion_limit": 100,
            "run_name": f"Audit-Chat: {(message or '')[:40]}",
            "tags": ["audit-chat"],
            "metadata": {
                "session_id": session_id,
                "thread_id": session_id,
                "domain": "audit",
            },
        }
        thread_snapshot = await executor.aget_state(config)
        is_resuming = bool(thread_snapshot.next)

        if is_resuming:
            inputs = {
                "messages": [HumanMessage(content=message)],
                "model_id": resolved_id,
                "session_id": session_id,
                "retry_count": 0,
                "step_counter": 0,
                "human_input": message,
            }
            snap_vals = getattr(thread_snapshot, "values", None)
            ckpt_temp_table = snap_vals.get("temp_table") if isinstance(snap_vals, dict) else None
            if ckpt_temp_table and not _is_temp_table_alive(ckpt_temp_table):
                logger.warning(f"🧹 [ResumeGuard] 断点临时表 `{ckpt_temp_table}` 已失效，已自动清空以防续跑报错。")
                inputs["temp_table"] = None
        else:
            from app.core.state_governance import create_turn_reset_patch

            snap_vals = getattr(thread_snapshot, "values", None)
            reset_patch = create_turn_reset_patch(snap_vals if isinstance(snap_vals, dict) else None)
            inputs = {
                **reset_patch,
                "tasks": [],
                "methodology": "",
                "business_scope": "",
                "sql_history": [],
                "evidence_row_count": 0,
                "has_error": False,
                "messages": [HumanMessage(content=message)],
                "model_id": resolved_id,
                "session_id": session_id,
                "step_counter": 0,
                "human_input": None,
            }

        if is_resuming:
            logger.warning(f">>> [状态中继] 会话 {session_id} 正在从挂起点 {thread_snapshot.next} 恢复执行...")

        config["callbacks"] = get_callbacks()

        budget_warning = None
        model_usage = usage_tracker.stats.daily_usage.get(resolved_id, 0)
        if model_usage > 5_000_000:
            logger.warning(
                f"!!! [高额开支警报] 节点 {resolved_id} 今日已烧过千万级 Token ({model_usage})，强制进入极端省流模式。"
            )
            budget_warning = "\n> [!WARNING]\n> **高成本开支预警**: 您的会话已产生异常高额消耗。系统已自动开启“深度脱水”归档模式以节省费用。"

        return config, inputs, budget_warning

    async def _finalize_run(
        self,
        executor,
        config: dict,
        session_id: str,
        message: str,
        state: _StreamRenderState,
        gate: EgressGate,
        is_sse: bool = False,
        background_tasks: Optional[BackgroundTasks] = None,
        user_id: Optional[str] = None,
    ) -> AsyncGenerator[str, None]:
        snapshot = await executor.aget_state(config)
        if snapshot.next:
            logger.warning(f">>> [状态预警] 会话 {session_id} 处于挂起状态: {snapshot.next}")
            if not gate.delivered_answer:
                suspended = "审计链路已挂起，正在等待人工业务指导..."
                for pkt in gate.render(
                    OutboundItem.progress({"stage": "SUSPENDED_FOR_REVIEW", "message": suspended}, status_frame(suspended))
                ):
                    yield pkt
                for pkt in _deliver(gate, state, OutboundItem.answer(render_human_review_card(snapshot.values))):
                    yield pkt

        if not state.answer_delivered and state.answer_raw_buffer:
            state.answer_delivered = True
            raw, state.answer_raw_buffer = state.answer_raw_buffer, ""
            for pkt in _deliver(gate, state, OutboundItem.answer(raw)):
                yield pkt

        state.ai_response_content = gate.delivered_answer
        history_manager.save_turn(session_id, message, state.ai_response_content)
        session_meta = _record_session_and_schedule_title(
            session_id, message, state.ai_response_content, background_tasks, user_id=user_id
        )
        if is_sse and session_meta and session_meta.get("title"):
            for pkt in gate.render(
                OutboundItem.title(session_id, session_meta["title"], session_meta.get("title_source", "fallback"))
            ):
                yield pkt

        try:
            full_history = history_manager.get_history(session_id)
            history_manager.dump_debug_history(session_id, full_history, state.internal_thoughts)
        except Exception as e:
            logger.error(f"调试转储失败: {e}")
        e2e_ms = (time.perf_counter() - state.request_start_ts) * 1000.0
        record_stream_runtime_sample(
            session_id=session_id,
            model_id=state.model_id,
            ttft_ms=state.first_token_ms,
            e2e_latency_ms=e2e_ms,
            tool_calls_total=state.tool_calls_total,
            tool_success_count=state.tool_success_count,
            total_tokens=state.total_tokens,
        )
        for pkt in gate.close():
            yield pkt

    async def _handle_stream_failure(
        self,
        err_msg: str,
        resolved_id: str,
        session_id: str,
        message: str,
        background_tasks: Optional[BackgroundTasks],
        state: _StreamRenderState,
        gate: EgressGate,
        is_sse: bool = False,
    ) -> AsyncGenerator[str, None]:
        logger.error(f"Agent Engine Error [run_id={state.root_run_id} | session={session_id} | model={resolved_id}]: {err_msg}")
        usage_tracker.record_failure(resolved_id, err_msg)
        err_packets = classify_and_render_error(
            err_msg=err_msg,
            resolved_id=resolved_id,
            usage_tracker=usage_tracker,
            model_manager=model_manager,
            background_tasks=background_tasks,
            run_id=state.root_run_id,
        )
        user_error_summary = (
            next((p.strip() for p in err_packets if p.strip() and not p.lstrip().startswith("[[[")), "")
            or "当前智能稽核服务暂时不可用，请稍后重试。"
        )
        for pkt in err_packets:
            for rendered in _deliver(gate, state, _failure_packet_item(pkt)):
                yield rendered
        if is_sse:
            for pkt in gate.render(
                OutboundItem(
                    ContentClass.DIAGNOSTIC,
                    SSEEventType.ERROR,
                    {"error": user_error_summary, "run_id": state.root_run_id},
                    user_alt=user_error_summary,
                )
            ):
                yield pkt
            for pkt in gate.render(OutboundItem.control()):
                yield pkt
        for pkt in gate.close():
            yield pkt
        history_manager.save_turn(session_id, message, gate.delivered_answer)


hsa_stream_coordinator = HSAStreamCoordinator()
