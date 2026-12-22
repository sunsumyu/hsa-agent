"""
app/api/legal_stream_coordinator.py
====================================
[Legal Agent Deep Module] 法律多轮辩法流式协调器
将民商事法律辩法引擎（事实审查、焦点三段论、红蓝攻防、神经符号门禁、HITL 人工补证中断、法官心证）
无缝转换为 argus-frontend (Rust/WASM) 协议流格式。

出站内容一律以 OutboundItem 交出口门禁 (app/api/egress) 放行与渲染：
降级原因、异常原文属诊断信息，仅管理员可见且永不进入历史；历史只落盘门禁放行后的交付正文。
章节格式化见 legal_section_formatters，出站条目装配见 legal_stream_items。
"""

from __future__ import annotations

import asyncio
from typing import Any, AsyncGenerator, Dict, Iterator, Optional, Tuple
from langgraph.checkpoint.memory import MemorySaver
from langgraph.types import Command
from loguru import logger

from app.api.egress import EgressGate, OutboundItem, Transport
from app.api.egress.contracts import Audience
from app.api.egress.legacy import status_frame
from app.api.stream_watchdog import iter_events_with_watchdog

from domains.legal.graph import build_legal_graph
from domains.legal.state.case_state import LegalCaseState
from domains.legal.agents.contract_reviewer import contract_reviewer
from domains.legal.agents.contract_drafter import contract_drafter
from domains.legal.agents.consultation_advisor import consultation_advisor
from domains.legal.agents.evidence_examiner import evidence_examiner
from domains.legal.agents.execution_advisor import execution_advisor
from app.core.memory.history import history_manager
from app.core.memory.session_store import session_store
from app.core.observability import get_callbacks
from app.infra.redis_client import redis_manager
from domains.legal.api.legal_section_formatters import (
    _format_aligner_section,  # noqa: F401  向后兼容导出
    _format_dialectic_section,  # noqa: F401
    _format_gate_section,  # noqa: F401
    _format_hitl_card,  # noqa: F401
    _format_planner_section,  # noqa: F401
    _render_dialectic_node,
)
from domains.legal.api.legal_stream_items import (
    _build_legal_title_and_done_items,
    _degraded_notice,
    _degraded_reason_item,
    _finalize_dialectic_items,
    _legal_engine_header_items,
    _legal_failure_items,
    _legal_in_flight_items,
    _telemetry_item,
)

_DIRECT_MODE_SPECS: Dict[str, Tuple[str, str, Any, str]] = {
    "contract_review": ("🔍 正在执行合同智能审查与高危红线排查...", "REVIEWER", contract_reviewer, "areview"),
    "contract_draft": ("📝 正在依据民法典及行业规范起草合规合同草案...", "DRAFTER", contract_drafter, "adraft"),
    "consultation": ("💬 正在梳理法律关系、博弈筹码与定制诉前谈判方案...", "ADVISOR", consultation_advisor, "aadvise"),
    "evidence_examination": ("📑 正在执行证据法定三性审查与举证质证推演...", "EXAMINER", evidence_examiner, "aexamine"),
    "execution_advisory": ("⚡ 正在审查执行依据、排查财产线索与制定强制执行方案...", "EXECUTION", execution_advisor, "aadvise"),
}

_MODE_RULES = (
    ("contract_review", ("【模式：合同审查】", "【模式：审查】", "模式：合同审查")),
    ("contract_draft", ("【模式：合同起草】", "【模式：起草】", "模式：合同起草")),
    ("consultation", ("【模式：诉前咨询】", "【模式：协商调解】", "模式：诉前咨询", "【模式：咨询】")),
    ("evidence_examination", ("【模式：证据质证】", "【模式：质证审查】", "模式：证据质证", "【模式：质证】")),
    ("execution_advisory", ("【模式：强制执行】", "【模式：执行查控】", "模式：强制执行", "【模式：执行】", "模式：执行查控")),
)

_CAUSE_RULES = (
    ("建设工程施工合同纠纷", ("工程", "施工", "承包", "分包", "转包", "资质", "实际施工人", "竣工", "工程款", "签证", "优先受偿权")),
    ("劳动争议纠纷", ("劳动", "辞退", "开除", "解雇", "二倍工资", "经济补偿金", "赔偿金", "加班费", "仲裁", "离职", "用人单位")),
    ("买卖合同纠纷", ("买卖", "货款", "交货", "收货", "产品", "货物", "采购", "标的物")),
    ("房屋租赁合同纠纷", ("租赁", "租房", "商铺", "退租", "押金", "转租", "房东", "租客", "免租期", "租金")),
    ("机动车交通事故责任纠纷", ("交通事故", "撞车", "交强险", "三者险", "商业险", "事故责任认定", "全责", "次责", "同等责任", "主责", "伤残等级")),
    ("公司股东出资与损害公司利益纠纷", ("未实缴出资", "抽逃出资", "出资加速到期", "人格混同", "刺破公司面纱", "损害公司利益")),
    ("知识产权与商业秘密侵权纠纷", ("知识产权", "商业秘密", "技术秘密", "著作权", "专利侵权", "商标侵权", "不正当竞争")),
    ("民间借贷纠纷", ("借条", "借据", "欠条", "借款", "借贷", "出借", "利息", "还钱", "欠钱", "欠款", "LPR", "转账")),
)

_ROLE_RULES = (
    ("plaintiff", ("【身份：原告律师】", "【角色：原告律师】")),
    ("defendant", ("【身份：被告律师】", "【角色：被告律师】")),
    ("corporate", ("【身份：企业法务】", "【角色：企业法务】")),
    ("citizen", ("【身份：大众维权】", "【角色：大众维权】", "【身份：当事人】")),
)

_ROLE_STATUS_MAP = {
    "plaintiff": "⚔️ 正在以【原告代理律师】视角拟定胜诉突围策略...",
    "defendant": "🛡️ 正在以【被告代理律师】视角挖掘原告证据硬伤与防御狙击...",
    "corporate": "🏢 正在以【企业法务总监】视角测算追偿可行性与草拟催告函...",
    "citizen": "🤝 正在以【当事人维权顾问】视角生成通俗白话指引与避坑清单...",
    "judge": "⚖️ 正在以【法官审判员】中立视角梳理案件事实与三段论要件...",
}


def _build_initial_legal_state(session_id: str, cause: str, role: str, message: str) -> LegalCaseState:
    return LegalCaseState(
        thread_id=session_id, messages=[], current_step="INIT", error_log=None, retry_count=0,
        is_awaiting_human=False, case_facts=[], evidence_items=[], dispute_foci=[],
        active_focus_id=None, dialectic_history=[], final_disposition=None, missing_evidence=[],
        metadata={"cause": cause, "user_question": message, "user_role": role},
    )


def _open_legal_gate(audience: Optional[Audience], is_sse: bool) -> EgressGate:
    """法律流出站门禁：放行判定与协议帧渲染的唯一出口（未提供受众时按普通用户处理）。"""
    return EgressGate(
        audience=audience or Audience.END_USER,
        transport=Transport.TYPED_SSE if is_sse else Transport.LEGACY_INBAND,
        domain="legal",
    )


def _audit_coord(action: str, session_id: str, tenant_id: Optional[str], user_id: Optional[str], *,
                 cause: str = "", status: str = "OK", detail: str = "") -> None:
    try:
        from domains.legal.security.audit_trail import legal_audit_trail
        legal_audit_trail.record(action=action, tenant_id=tenant_id, user_id=user_id,
                                 session_id=session_id, cause_of_action=cause, status=status, detail=detail)
    except Exception as exc:
        logger.debug(f"[LegalStreamAudit] 记录跳过: {exc}")


def _record_legal_session_turn(
    session_id: str, message: str, ai_reply: str, background_tasks: Optional[Any] = None, user_id: Optional[str] = None
) -> Optional[Dict[str, Any]]:
    try:
        meta = session_store.record_turn(session_id, message, ai_reply, domain="legal", user_id=user_id)
        if meta.get("should_refine_title") and background_tasks is not None:
            background_tasks.add_task(session_store.refine_title_in_background, session_id, message, ai_reply, domain="legal")
        return meta
    except Exception as exc:
        logger.warning(f"[LegalStream] 会话元数据记录失败 [Session: {session_id}]: {exc}")
        return None


def _persist_turn_and_close(
    gate: EgressGate,
    session_id: str,
    message: str,
    background_tasks: Optional[Any],
    user_id: Optional[str],
) -> Iterator[str]:
    """以门禁放行后的交付正文落盘，再下发会话标题与结束信封。"""
    history_manager.save_turn(session_id, message, gate.delivered_answer)
    meta = _record_legal_session_turn(
        session_id, message, gate.delivered_answer, background_tasks=background_tasks, user_id=user_id
    )
    for item in _build_legal_title_and_done_items(session_id, meta):
        yield from gate.render(item)


async def _stream_direct_legal_mode(
    mode: str,
    session_id: str,
    message: str,
    background_tasks: Optional[Any] = None,
    gate: Optional[EgressGate] = None,
    user_id: Optional[str] = None,
) -> AsyncGenerator[str, None]:
    gate = gate or _open_legal_gate(None, is_sse=False)
    status_text, role_tag, runner_obj, method_name = _DIRECT_MODE_SPECS[mode]
    for pkt in gate.render(OutboundItem.progress({"message": status_text}, status_frame(status_text))):
        yield pkt
    text, usage = await getattr(runner_obj, method_name)(message)
    degraded = bool(isinstance(usage, dict) and usage.get("degraded"))
    full_text = f"{text}{_degraded_notice()}" if degraded else text
    items = [OutboundItem.answer(full_text)]
    reason_item = _degraded_reason_item(usage)
    if reason_item:
        items.append(reason_item)
    items.append(
        _telemetry_item(role_tag, int(usage.get("prompt", 0)), int(usage.get("completion", 0)), degraded, legacy_prefix="\n\n")
    )
    for item in items:
        for pkt in gate.render(item):
            yield pkt
    for pkt in _persist_turn_and_close(gate, session_id, message, background_tasks, user_id):
        yield pkt


class LegalStreamCoordinator:
    """民商事法律辩法核心流式编排器（支持 LangGraph HITL 中断与可注入持久化检查点）"""

    def __init__(self, checkpointer: Optional[Any] = None):
        self._checkpointer = checkpointer if checkpointer is not None else MemorySaver()
        self._graph = build_legal_graph(checkpointer=self._checkpointer, enable_hitl=True)

    def bind_checkpointer(self, checkpointer: Any) -> None:
        """在应用生命周期启动时绑定持久化 Checkpointer 并重建编排图。"""
        from langgraph.checkpoint.base import BaseCheckpointSaver

        if checkpointer is None or not isinstance(checkpointer, BaseCheckpointSaver):
            if checkpointer is not None:
                logger.warning(
                    f"[LegalStreamCoordinator] 非法 Checkpointer 类型 {type(checkpointer).__name__}，保留当前 Saver"
                )
            return
        self._checkpointer = checkpointer
        self._graph = build_legal_graph(checkpointer=checkpointer, enable_hitl=True)

    def _detect_mode(self, message: str) -> str:
        for mode, markers in _MODE_RULES:
            if any(m in message for m in markers):
                return mode
        return "dialectic"

    def _detect_cause(self, message: str) -> str:
        for cause, keywords in _CAUSE_RULES:
            if any(kw in message for kw in keywords):
                return cause
        return "民商事综合纠纷"

    def _detect_role(self, message: str) -> str:
        for role, markers in _ROLE_RULES:
            if any(m in message for m in markers):
                return role
        return "judge"

    async def _stream_dialectic_graph(
        self,
        *,
        session_id: str,
        message: str,
        cause: str,
        role: str,
        is_resuming: bool,
        config: Dict[str, Any],
        background_tasks: Optional[Any] = None,
        gate: EgressGate,
        user_id: Optional[str] = None,
    ) -> AsyncGenerator[str, None]:
        start_status = "🔄 已接收补充材料，正在恢复辩法推演..." if is_resuming else _ROLE_STATUS_MAP.get(
            role, "⚖️ 正在分析民商事案件事实与争议焦点..."
        )
        graph_input: Any = Command(resume=message) if is_resuming else _build_initial_legal_state(session_id, cause, role, message)
        for pkt in gate.render(OutboundItem.progress({"message": start_status}, status_frame(start_status))):
            yield pkt

        token_usage: Dict[str, Any] = {"prompt": 0, "completion": 0, "model_id": "Argus-Legal"}
        try:
            async for is_heartbeat, event in iter_events_with_watchdog(
                self._graph.astream(graph_input, config),
                idle_timeout_s=90.0,
                heartbeat_interval_s=15.0,
            ):
                if is_heartbeat:
                    hb_text = "⏳ 正在深度辩法推演中..."
                    for pkt in gate.render(OutboundItem.progress({"heartbeat": True, "message": hb_text}, status_frame(hb_text))):
                        yield pkt
                    continue
                for node_name, node_output in event.items():
                    if not isinstance(node_output, dict):
                        continue
                    meta = node_output.get("metadata") or {}
                    if isinstance(meta.get("token_usage"), dict):
                        token_usage = meta["token_usage"]
                    rendered = _render_dialectic_node(node_name, node_output, cause)
                    if rendered is None:
                        continue
                    status_text, section_text = rendered
                    for item in (
                        OutboundItem.progress({"message": status_text}, status_frame(status_text)),
                        OutboundItem.answer(section_text),
                    ):
                        for pkt in gate.render(item):
                            yield pkt
                    if node_name != "REPORTER":
                        await asyncio.sleep(0.02)

            post_snapshot = await self._graph.aget_state(config)
            hitl_values = (post_snapshot.values or {}) if (post_snapshot and post_snapshot.next) else None
            for item in _finalize_dialectic_items(
                delivered_answer=gate.delivered_answer, token_usage=token_usage, hitl_values=hitl_values
            ):
                for pkt in gate.render(item):
                    yield pkt
        except Exception as exc:
            logger.exception("Legal Agent 推演异常")
            for item in _legal_failure_items(exc):
                for pkt in gate.render(item):
                    yield pkt
        for pkt in _persist_turn_and_close(gate, session_id, message, background_tasks, user_id):
            yield pkt

    async def coordinate_legal_stream(
        self,
        *,
        session_id: str,
        message: str,
        background_tasks: Optional[Any] = None,
        is_sse: bool = False,
        user_id: Optional[str] = None,
        tenant_id: Optional[str] = None,
        audience: Optional[Audience] = None,
    ) -> AsyncGenerator[str, None]:
        from domains.legal.security.case_isolation import LegalEthicalWallError, build_scoped_thread_id, verify_case_access

        gate = _open_legal_gate(audience, is_sse)
        try:
            verify_case_access(session_id, tenant_id=tenant_id, user_id=user_id)
        except LegalEthicalWallError as exc:
            _audit_coord("ETHICAL_WALL", session_id, tenant_id, user_id, status="DENIED", detail=str(exc))
            for item in (OutboundItem.answer(f"🔒 {exc}"), OutboundItem.control()):
                for pkt in gate.render(item):
                    yield pkt
            return

        with redis_manager.dist_lock(f"session:in_flight:{session_id}", timeout=30) as acquired:
            if acquired is False:
                logger.warning(f"⚠️ [法律会话并发拦截] 会话 {session_id} 正在执行推演，拒绝并发请求。")
                for item in _legal_in_flight_items():
                    for pkt in gate.render(item):
                        yield pkt
                return

            scoped_tid = build_scoped_thread_id(session_id, tenant_id=tenant_id, user_id=user_id)
            config = {"configurable": {"thread_id": scoped_tid}}
            snapshot = await self._graph.aget_state(config)
            is_resuming = bool(snapshot and snapshot.next)
            cause, role = self._detect_cause(message), self._detect_role(message)
            if is_resuming and snapshot.values:
                prev_meta = snapshot.values.get("metadata") or {}
                cause, role = prev_meta.get("cause", cause), prev_meta.get("user_role", role)

            mode = self._detect_mode(message)
            config = {
                "configurable": {"thread_id": scoped_tid},
                "callbacks": get_callbacks(),
                "run_name": f"Legal-Dialectic: {cause}",
                "tags": ["legal-agent", f"mode:{mode}"],
                "metadata": {
                    "session_id": session_id,
                    "thread_id": scoped_tid,
                    "domain": "legal",
                    "cause": cause,
                    "role": role,
                    "user_id": user_id or session_id,
                },
            }
            _audit_coord("COORDINATOR_STREAM", session_id, tenant_id, user_id, cause=cause, detail=mode)
            for item in _legal_engine_header_items():
                for pkt in gate.render(item):
                    yield pkt

            if mode != "dialectic":
                async for pkt in _stream_direct_legal_mode(
                    mode, session_id, message, background_tasks=background_tasks, gate=gate, user_id=user_id
                ):
                    yield pkt
                return
            async for pkt in self._stream_dialectic_graph(
                session_id=session_id, message=message, cause=cause, role=role, is_resuming=is_resuming, config=config,
                background_tasks=background_tasks, gate=gate, user_id=user_id
            ):
                yield pkt


legal_stream_coordinator = LegalStreamCoordinator()
