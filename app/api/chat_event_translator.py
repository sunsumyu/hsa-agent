"""
app/api/chat_event_translator.py
================================
[SPEC-227 / Matt Pocock Deep Module] LangGraph 事件定级状态机

把 LangGraph v2 事件翻译为带级别的出站条目 (OutboundItem)：
- 交付节点 (REPORTER) 的输出 → 交付正文，原文缓冲后整文门禁
- 模型思维链 → REASONING；其余节点文本 → NODE_INTERMEDIATE
- 节点切换 → PROGRESS（仅登记过的展示名）+ 管理员专属的 3D 联动帧
- 工具事件 → TOOL_IO（仅管理员视图装载出入参）；用量 → TELEMETRY

输出不变式: 本模块只做「来源 → 级别」的定级，不决定谁可见，也不拼装协议帧；
放行与渲染统一由 EgressGate (app/api/egress) 执行。
未登记节点一律按中间文本定级（默认拒绝）。
"""

from __future__ import annotations
import time
from typing import Iterator, List, Optional
from loguru import logger

from app.core.evaluation.telemetry import mark_active_first_token
from app.api.egress import DELIVERABLE_NODES, ContentClass, OutboundItem, legacy_frame_class
from app.api.egress.legacy import status_frame
from app.api.egress.normalize import normalize_message_text, normalize_model_chunk
from app.api.events.sse_contract import SSEEventType
from app.api.stream_protocol_renderer import get_stage_display_label
from app.api.chat_stream import (
    emit_node_status,
    emit_tool_start_events,
    format_resource_telemetry,
    format_tool_trace_packet,
)


class _StreamRenderState:
    """流式渲染会话状态数据契约 (SSOT)"""

    def __init__(self, model_id: str = "default"):
        self.ai_response_content = ""
        self.active_node = "init"
        self.internal_thoughts: List[str] = []
        self.root_run_id: Optional[str] = None
        self.answer_raw_buffer: str = ""  # 交付节点流式片段的原文缓冲（交付时整文门禁）
        self.answer_delivered: bool = False
        self.model_id = model_id
        self.request_start_ts: float = time.perf_counter()
        self.first_token_ms: Optional[float] = None
        self.tool_calls_total, self.tool_success_count, self.total_tokens = 0, 0, 0


class _LangGraphEventTranslator:
    """LangGraph v2 事件 → 带级别的出站条目 翻译状态机 (内部缝)"""

    def __init__(self, session_id: str, include_tool_io: bool = False):
        self._session_id = session_id
        self._include_tool_io = include_tool_io  # 管理员视图：携带工具出入参

    def _emit_root_run_envelope(self, event: dict, name: str, lg_node: str, kind: str, state: _StreamRenderState) -> Iterator[OutboundItem]:
        logger.debug(f">>> [STREAM] kind={kind} | name={name} | lg_node={lg_node}")
        if kind != "on_chain_start" or state.root_run_id:
            return
        state.root_run_id = event.get("run_id")
        if not state.root_run_id:
            return
        yield OutboundItem(
            ContentClass.DIAGNOSTIC,
            SSEEventType.ENGINE,
            {"root_run_id": str(state.root_run_id), "session_id": self._session_id},
        )

    @staticmethod
    def _stage_label(lg_node: str, name: str) -> str:
        return get_stage_display_label((lg_node or name).upper()) or "引擎推演"

    @staticmethod
    def _origin(lg_node: str, state: _StreamRenderState) -> str:
        """模型事件的节点来源：事件自带的 langgraph_node 优先，缺失时退回最近一次节点切换。

        只认 active_node 会在流被中途订阅或重放时（错过 REPORTER 的 chain_start）把交付正文
        误判成中间文本而整条拦截。
        """
        return (lg_node or "").upper() or state.active_node

    def _handle_chat_model_stream(self, event: dict, name: str, lg_node: str, state: _StreamRenderState) -> Iterator[OutboundItem]:
        normalized = normalize_model_chunk(event["data"]["chunk"])
        if not normalized.reasoning and not normalized.content:
            return
        if state.first_token_ms is None:
            state.first_token_ms = round((time.perf_counter() - state.request_start_ts) * 1000.0, 2)
            mark_active_first_token()
        stage_label = self._stage_label(lg_node, name)
        if normalized.reasoning:
            yield OutboundItem.thought(ContentClass.REASONING, stage_label, normalized.reasoning)
        if not normalized.content:
            return
        if self._origin(lg_node, state) in DELIVERABLE_NODES:
            state.answer_raw_buffer += normalized.content  # 原文缓冲：交付时整文门禁，严禁片段过滤
        else:
            yield OutboundItem.thought(ContentClass.NODE_INTERMEDIATE, stage_label, normalized.content)

    def _handle_chain_start(self, name: str, lg_node: str, state: _StreamRenderState) -> Iterator[OutboundItem]:
        check_name = (lg_node or name).upper()
        display_label = get_stage_display_label(check_name)
        if not display_label:
            return
        state.active_node = "REPORTER" if check_name in DELIVERABLE_NODES else "EXPERT"
        for frame in emit_node_status(check_name, name):
            # 渲染器只产出既定的带内帧文本；每一帧在此定级后交出口门禁放行
            frame_class = legacy_frame_class(frame)
            if frame_class is ContentClass.PROGRESS:
                yield OutboundItem(
                    frame_class,
                    SSEEventType.STATUS,
                    {"node": check_name, "name": name, "display_name": display_label},
                    frame,
                )
            else:
                yield OutboundItem(frame_class, legacy=frame)

    def _handle_tool_event(self, kind: str, event: dict, state: _StreamRenderState) -> Iterator[OutboundItem]:
        tool_name = event["name"]
        if kind == "on_tool_start":
            inputs_data = event["data"]["input"] or {}
            logger.info(f"审计工具执行: {tool_name} -> {inputs_data}")
            if self._include_tool_io:
                yield OutboundItem(ContentClass.TOOL_IO, SSEEventType.ACTION, {"tool": tool_name, "inputs": inputs_data})
                for frame in emit_tool_start_events(tool_name, inputs_data):
                    yield OutboundItem(legacy_frame_class(frame), legacy=frame)
            return
        output = event["data"].get("output", "")
        state.tool_calls_total += 1
        if '"is_success": false' not in str(output).lower() and '"status": "error"' not in str(output).lower():
            state.tool_success_count += 1
        if self._include_tool_io:
            yield OutboundItem(
                ContentClass.TOOL_IO,
                SSEEventType.ACTION,
                {"tool": tool_name, "stage": "end", "output": str(output)[:300]},
            )
            trace_pkt = format_tool_trace_packet(tool_name, output)
            if trace_pkt:
                yield OutboundItem(ContentClass.TOOL_IO, legacy=trace_pkt)

    def _handle_chat_model_end(self, event: dict, name: str, lg_node: str, state: _StreamRenderState) -> Iterator[OutboundItem]:
        output = (event.get("data", {}) or {}).get("output")
        final_text = normalize_message_text(output) if output is not None else ""
        if (
            self._origin(lg_node, state) in DELIVERABLE_NODES and final_text and not state.answer_delivered
            and len(final_text) > len(state.answer_raw_buffer)
        ):
            state.answer_raw_buffer = final_text  # 完整消息优先于流式片段拼接
        usage = getattr(output, "usage_metadata", {}) if output else {}
        if isinstance(usage, dict):
            state.total_tokens += int(usage.get("total_tokens") or 0)
        if usage:
            yield OutboundItem(
                ContentClass.TELEMETRY,
                SSEEventType.RESOURCE,
                {"role": lg_node or name, "usage": usage},
                format_resource_telemetry(usage, lg_node or name),
            )

    def _handle_chain_end(self, event: dict, lg_node: str, state: _StreamRenderState) -> Iterator[OutboundItem]:
        output = (event.get("data", {}) or {}).get("output", {}) or {}
        if isinstance(output, dict) and isinstance(output.get("internal_steps"), list):
            state.internal_thoughts.extend([str(s) for s in output["internal_steps"]])
        if (lg_node or "").upper() not in DELIVERABLE_NODES or not isinstance(output, dict) or not output.get("messages"):
            return
        last_msg = output["messages"][-1]
        if not hasattr(last_msg, "content") or state.answer_delivered:
            return
        final_text = normalize_message_text(last_msg)
        if not final_text:
            return
        state.answer_delivered = True
        state.answer_raw_buffer = ""
        yield OutboundItem.answer(final_text)

    def _handle_custom_event(self, event: dict) -> Iterator[OutboundItem]:
        if event.get("name") != "progress_status":
            return
        data = event.get("data") or {}
        msg = str(data.get("message") or "").strip() if isinstance(data, dict) else str(data).strip()
        if not msg:
            return
        yield OutboundItem(
            ContentClass.PROGRESS,
            SSEEventType.STATUS,
            {"node": str(data.get("node", "")) if isinstance(data, dict) else "", "display_name": msg},
            status_frame(msg),
        )

    def translate(self, event: dict, state: _StreamRenderState) -> Iterator[OutboundItem]:
        """将单个 astream_events 事件翻译为 0..N 个带级别的出站条目 (同步纯转换, 无 IO)"""
        kind = event["event"]
        name = str(event.get("name", ""))
        lg_node = event.get("metadata", {}).get("langgraph_node", "")

        if kind in ("on_chain_start", "on_chat_model_start"):
            yield from self._emit_root_run_envelope(event, name, lg_node, kind, state)
        if kind == "on_custom_event":
            yield from self._handle_custom_event(event)
        elif kind == "on_chat_model_stream":
            yield from self._handle_chat_model_stream(event, name, lg_node, state)
        elif kind == "on_chain_start":
            yield from self._handle_chain_start(name, lg_node, state)
        elif kind in ("on_tool_start", "on_tool_end"):
            yield from self._handle_tool_event(kind, event, state)
        elif kind == "on_chat_model_end":
            yield from self._handle_chat_model_end(event, name, lg_node, state)
        elif kind == "on_chain_end":
            yield from self._handle_chain_end(event, lg_node, state)
