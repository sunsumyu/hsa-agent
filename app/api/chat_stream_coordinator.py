"""
app/api/chat_stream_coordinator.py
================================
通用流式对话编排调度器 (Generic Domain-Dispatching Chat Stream Coordinator)。

底座本身不包含任何特定业务域（医保审计 / 法律辩法）的图谱或提示词，
而是通过 ``cores.domains.DomainRegistry`` 将流式对话请求动态路由到已启用的
``DomainPlugin``；若未启用任何业务域插件，则经 ``EgressGate`` 返回明确提示。
"""

from __future__ import annotations

from typing import AsyncGenerator, Dict, Optional

from fastapi import BackgroundTasks, Request

from app.api.chat_event_translator import _LangGraphEventTranslator, _StreamRenderState
from app.api.egress import ContentClass, EgressGate, OutboundItem, Transport, resolve_audience
from app.api.events.sse_contract import SSEEventType
from cores.domains.registry import DomainRegistry

__all__ = [
    "ChatStreamCoordinator",
    "chat_stream_coordinator",
    "_LangGraphEventTranslator",
    "_StreamRenderState",
]


def _resolve_stream_is_sse(request: Optional[Request], stream_format: str) -> bool:
    if stream_format == "sse":
        return True
    if stream_format == "legacy":
        return False
    accept_hdr = getattr(request, "headers", {}).get("accept", "") if request else ""
    q_fmt = getattr(request, "query_params", {}).get("format", "") if request else ""
    return ("text/event-stream" in str(accept_hdr)) or (str(q_fmt) == "sse")


def _render_terminal_notice(
    *,
    audience: Any,
    is_sse: bool,
    domain: str,
    notice: str,
    emit_error: bool = False,
) -> list[str]:
    """Render a single terminal notice through EgressGate and close cleanly."""
    gate = EgressGate(
        audience=audience,
        transport=Transport.TYPED_SSE if is_sse else Transport.LEGACY_INBAND,
        domain=domain,
    )
    packets: list[str] = list(gate.render(OutboundItem.answer(notice)))
    if is_sse:
        if emit_error:
            packets.extend(
                gate.render(
                    OutboundItem(
                        ContentClass.DIAGNOSTIC,
                        SSEEventType.ERROR,
                        {"error": notice},
                        user_alt=notice,
                    )
                )
            )
        packets.extend(gate.render(OutboundItem.control()))
    packets.extend(gate.close())
    return packets


class ChatStreamCoordinator:
    """通用流式推演调度器：按 DomainRegistry 优先级分发至匹配域插件。"""

    def __init__(self) -> None:
        self._last_question_by_session: Dict[str, str] = {}

    def _track_repeated_question(self, session_id: str, message: str) -> None:
        if not session_id or not message:
            return
        prev = self._last_question_by_session.get(session_id)
        if prev is not None:
            from app.core.evaluation.badcase_collector import badcase_collector

            badcase_collector.check_and_record_repeated_question(
                message,
                prev,
                session_id=session_id,
            )
        if len(self._last_question_by_session) >= 2000:
            self._last_question_by_session.clear()
        self._last_question_by_session[session_id] = message

    async def coordinate_stream(
        self,
        *,
        request: Optional[Request],
        background_tasks: Optional[BackgroundTasks],
        session_id: str,
        model_id: Optional[str],
        message: str,
        stream_format: str = "auto",
    ) -> AsyncGenerator[str, None]:
        self._track_repeated_question(session_id, message)
        is_sse = _resolve_stream_is_sse(request, stream_format)
        req_headers = getattr(request, "headers", None)
        req_user_id = req_headers.get("X-User-Id") if req_headers else None
        audience = resolve_audience(request)

        plugin = DomainRegistry.match_chat_plugin(model_id, message)
        if plugin is None:
            for pkt in _render_terminal_notice(
                audience=audience,
                is_sse=is_sse,
                domain="generic",
                notice="当前未启用匹配的业务域插件（请检查 ARGUS_ENABLED_DOMAINS 配置）。",
                emit_error=True,
            ):
                yield pkt
            return

        from app.core.config import settings
        from app.core.guardrails.run_budget_guard import RunBudgetExceededError, RunBudgetPolicy, run_budget_scope
        from app.core.tool_engine.loop_detector import action_loop_scope

        budget_policy = RunBudgetPolicy(
            max_total_tokens=getattr(settings, "run_max_total_tokens", 200_000),
            max_cost_usd=getattr(settings, "run_max_cost_usd", None),
            max_steps=getattr(settings, "run_max_steps", 40),
        )
        try:
            with run_budget_scope(budget_policy), action_loop_scope():
                async for chunk in plugin.coordinate_stream(
                    request=request,
                    background_tasks=background_tasks,
                    session_id=session_id,
                    model_id=model_id,
                    message=message,
                    stream_format=stream_format,
                    is_sse=is_sse,
                    user_id=req_user_id,
                    audience=audience,
                ):
                    yield chunk
        except RunBudgetExceededError:
            for pkt in _render_terminal_notice(
                audience=audience,
                is_sse=is_sse,
                domain=getattr(plugin, "name", "generic"),
                notice="本次推演已触发单轮安全预算上限，已自动中止以防止资源过载，请缩小查询范围后重试。",
            ):
                yield pkt


chat_stream_coordinator = ChatStreamCoordinator()
