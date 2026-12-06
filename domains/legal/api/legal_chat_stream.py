"""
app/api/legal_chat_stream.py
============================
[Legal Agent] /legal/chat 流式生成器（薄控制器的流式实现）

逐节点把辩法图输出装配为 data: {json} 帧。出站内容一律以 OutboundItem 交出口门禁
(app/api/egress) 放行与渲染：
- 节点载荷属法律文书内容（含法理门禁的实体法理由），按交付正文放行；
- 未归类异常的原文属诊断信息，仅管理员可见。
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, AsyncGenerator, Dict, List, Optional, Tuple

from fastapi import BackgroundTasks
from loguru import logger

from app.api.egress import ContentClass, EgressGate, OutboundItem, Transport
from app.api.egress.contracts import Audience
from domains.legal.api.legal_stream_coordinator import _record_legal_session_turn
from app.core.memory.history import history_manager
from app.core.observability import get_callbacks
from domains.legal.graph import build_legal_graph
from domains.legal.security.case_isolation import build_scoped_thread_id
from domains.legal.state.case_state import LegalCaseState

if TYPE_CHECKING:
    from domains.legal.api.routes.legal_chat import LegalChatRequest


def _persist_legal_chat_turn(
    thread_id: str,
    message: str,
    final_disposition: str,
    summaries: List[str],
    background_tasks: Optional[BackgroundTasks],
    user_id: Optional[str] = None,
) -> None:
    """Persist legal chat endpoint turn to HistoryManager and SessionStore."""
    ai_reply = final_disposition or "\n".join(s for s in summaries if s)
    try:
        history_manager.save_turn(thread_id, message, ai_reply)
        _record_legal_session_turn(
            thread_id, message, ai_reply, background_tasks=background_tasks, user_id=user_id
        )
    except Exception as exc:
        logger.warning(f"[LegalChatRoute] 会话历史保存失败 [Thread: {thread_id}]: {exc}")


def _build_legal_node_payload(
    node_name: str,
    node_output: Dict[str, Any],
    summaries: List[str],
) -> Tuple[Dict[str, Any], Optional[str]]:
    """Build streamed JSON payload for one legal graph node and capture disposition/summary."""
    payload: Dict[str, Any] = {
        "node": node_name,
        "step": node_output.get("current_step", node_name),
        "error_log": node_output.get("error_log"),
    }
    disposition: Optional[str] = None
    if node_name == "ALIGNER":
        facts = [f.narrative if hasattr(f, "narrative") else f.get("narrative") for f in node_output.get("case_facts", [])]
        evidence = [e.title if hasattr(e, "title") else e.get("title") for e in node_output.get("evidence_items", [])]
        payload["summary"] = f"已提取客观事实 {len(facts)} 项，证据凭证 {len(evidence)} 项"
        payload["evidence"] = evidence
        summaries.append(payload["summary"])
    elif node_name == "PLANNER":
        foci = node_output.get("dispute_foci", [])
        payload["summary"] = f"锁定核心争议焦点 {len(foci)} 项"
        payload["foci"] = [f.issue_statement if hasattr(f, "issue_statement") else f.get("issue_statement") for f in foci]
        summaries.append(payload["summary"])
    elif node_name == "DIALECTIC":
        turns = node_output.get("dialectic_history", [])
        if turns:
            latest = turns[-1]
            payload["dialectic"] = {
                "focus_id": latest.target_focus_id if hasattr(latest, "target_focus_id") else latest.get("target_focus_id"),
                "counter_strategy": latest.counter_strategy if hasattr(latest, "counter_strategy") else latest.get("counter_strategy"),
            }
    elif node_name == "GATE":
        passed = node_output.get("current_step") == "GATE_PASS"
        payload["gate_passed"] = passed
        if not passed:
            payload["warning"] = node_output.get("error_log")
    elif node_name == "REPORTER":
        disposition = str(node_output.get("final_disposition") or "")
        payload["final_disposition"] = disposition
        rep_meta = node_output.get("metadata") or {}
        if rep_meta.get("quality_score"):
            payload["quality_score"] = rep_meta["quality_score"]
        if rep_meta.get("procedural_advisory"):
            payload["procedural_advisory"] = rep_meta["procedural_advisory"]
    return payload, disposition


def _legal_json_failure_item(exc: BaseException) -> OutboundItem:
    """未归类异常：普通用户只收到通用提示，异常原文仅管理员可见。"""
    return OutboundItem(
        ContentClass.DIAGNOSTIC,
        data={"error": str(exc), "node": "SYSTEM_EXCEPTION"},
        user_alt={
            "error": "法律辩法推理中断，请稍后重试；如持续异常，请联系系统管理员。",
            "node": "SYSTEM_EXCEPTION",
        },
    )


async def legal_stream_generator(
    req: "LegalChatRequest",
    background_tasks: Optional[BackgroundTasks] = None,
    user_id: Optional[str] = None,
    checkpointer: Optional[Any] = None,
    tenant_id: Optional[str] = None,
    audience: Optional[Audience] = None,
) -> AsyncGenerator[str, None]:
    """流式执行图并逐节点 yield 事件（出站条目一律经出口门禁放行与渲染）。"""
    gate = EgressGate(audience=audience or Audience.END_USER, transport=Transport.LEGAL_JSON, domain="legal")
    graph = build_legal_graph(checkpointer=checkpointer, enable_hitl=req.enable_hitl)
    scoped_tid = build_scoped_thread_id(req.thread_id, tenant_id=tenant_id, user_id=user_id)
    initial_state: LegalCaseState = {
        "thread_id": req.thread_id,
        "messages": [],
        "metadata": {"cause": req.cause_of_action, "user_question": req.message},
        "current_step": "INIT",
        "error_log": None,
        "retry_count": 0,
        "is_awaiting_human": False,
        "case_facts": [],
        "evidence_items": [],
        "dispute_foci": [],
        "active_focus_id": req.active_focus_id,
        "dialectic_history": [],
        "final_disposition": None,
    }

    final_disposition = ""
    summaries: List[str] = []
    config = {
        "configurable": {"thread_id": scoped_tid},
        "callbacks": get_callbacks(),
        "run_name": f"Legal-Chat: {req.cause_of_action}",
        "tags": ["legal-agent"],
        "metadata": {
            "session_id": req.thread_id,
            "thread_id": scoped_tid,
            "domain": "legal",
            "cause": req.cause_of_action,
            "user_id": user_id or req.thread_id,
        },
    }
    try:
        async for event in graph.astream(initial_state, config):
            for node_name, node_output in event.items():
                payload, disp = _build_legal_node_payload(node_name, node_output, summaries)
                if disp is not None:
                    final_disposition = disp
                for frame in gate.render(OutboundItem(ContentClass.ANSWER, data=payload)):
                    yield frame

        _persist_legal_chat_turn(
            req.thread_id, req.message, final_disposition, summaries, background_tasks, user_id=user_id
        )
        for frame in gate.render(OutboundItem.control()):
            yield frame
    except Exception as e:
        logger.exception("Legal Agent 流式推演异常")
        for frame in gate.render(_legal_json_failure_item(e)):
            yield frame
