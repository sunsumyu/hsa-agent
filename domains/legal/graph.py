"""
domains/legal/graph.py
======================
民商事法律辩法多智能体编排图 (LangGraph)。
支持：
1. 真实 LLM 语义抽取、焦点三段论、红蓝攻防与法官心证（失败自动回退确定性规则）
2. 神经符号硬门禁 (LegalLogicGate)
3. 人工介入循环 (HITL): 当关键证据缺失或仅停留在口头陈述未核验时，主动 interrupt() 挂起等待用户补充证据或选择跳过继续
"""

from __future__ import annotations

from typing import Any, Dict, List, Optional
from langgraph.graph import StateGraph, END
from langgraph.types import interrupt

from app.core.context.context import principal_context
from app.core.governance.human_gate import human_gate
from app.core.rag.citation_ledger import merge_citation_ledgers
from domains.legal.state.case_state import DisputeFocus, LegalCaseState
from domains.legal.agents.fact_extractor import FactExtractor
from domains.legal.agents.focus_planner import FocusPlanner
from domains.legal.agents.dialectic_arguer import DialecticArguer
from domains.legal.agents.judge_adjudicator import JudgeAdjudicator
from domains.legal.eval.legal_judge import hybrid_legal_judge
from domains.legal.gates.legal_calculators import build_quantitative_summary
from domains.legal.gates.legal_logic_gate import LegalLogicGate
from domains.legal.gates.procedural_advisory import build_procedural_and_guarantee_advisory
from domains.legal.registry.law_grounding import (
    audit_and_append_citations,
    retrieve_grounded_statutes,
)

MAX_DIALECTIC_FOCI = 3
_SKIP_HINTS = ("跳过", "继续", "没有", "暂无", "不补", "直接评判", "按现有")


def _merge_usage(meta: Dict[str, Any], usage: Dict[str, Any]) -> Dict[str, Any]:
    if not usage:
        return meta
    prev = dict(meta.get("token_usage") or {"prompt": 0, "completion": 0, "model_id": "rule-fallback"})
    prev["prompt"] = int(prev.get("prompt", 0)) + int(usage.get("prompt", 0))
    prev["completion"] = int(prev.get("completion", 0)) + int(usage.get("completion", 0))
    model_id = usage.get("model_id")
    if model_id and (model_id != "rule-fallback" or not prev.get("model_id")):
        prev["model_id"] = model_id
    if usage.get("degraded"):
        prev["degraded"] = True
        prev["degrade_reason"] = usage.get("degrade_reason", "fallback")
    elif usage.get("degraded") is False:
        prev.setdefault("degraded", False)
    new_meta = dict(meta)
    new_meta["token_usage"] = prev
    return new_meta


async def aligner_node(state: LegalCaseState):
    extractor = FactExtractor()
    meta = dict(state.get("metadata") or {})
    user_q = meta.get("user_question", "")
    facts, evidence, missing, usage = await extractor.aextract(user_q)
    structured_metrics = extractor.extract_metrics(user_q)
    meta = _merge_usage(meta, usage)
    return {
        "case_facts": facts,
        "evidence_items": evidence,
        "missing_evidence": missing,
        "structured_metrics": structured_metrics,
        "metadata": meta,
        "current_step": "ALIGNER",
    }


async def planner_node(state: LegalCaseState):
    planner = FocusPlanner()
    meta = dict(state.get("metadata") or {})
    cause = meta.get("cause", "民间借贷纠纷")
    user_q = meta.get("user_question", "")
    grounded_ctx, fetched_ledger = await retrieve_grounded_statutes(cause, user_q)
    merged_ledger = merge_citation_ledgers(state.get("citation_ledger"), fetched_ledger)
    foci, usage = await planner.aplan(cause, user_q, grounded_statutes=grounded_ctx)
    meta = _merge_usage(meta, usage)
    return {
        "dispute_foci": foci,
        "active_focus_id": state.get("active_focus_id") or (foci[0].focus_id if foci else None),
        "citation_ledger": merged_ledger,
        "metadata": meta,
        "current_step": "PLANNER",
    }


def _select_dialectic_foci(
    foci: List[DisputeFocus],
    active_focus_id: Optional[str],
    history: List[Any],
) -> List[DisputeFocus]:
    """按 active_focus_id 优先排序，选出待辩论的多维争议焦点（最多 3 项）。"""
    if not foci:
        return []
    ordered = list(foci)
    if active_focus_id:
        prioritized = [f for f in ordered if f.focus_id == active_focus_id]
        others = [f for f in ordered if f.focus_id != active_focus_id]
        ordered = prioritized + others

    debated_ids = {
        t.target_focus_id if hasattr(t, "target_focus_id") else t.get("target_focus_id")
        for t in history
    }
    pending = [f for f in ordered if f.focus_id not in debated_ids]
    targets = pending if pending else ordered
    return targets[:MAX_DIALECTIC_FOCI]


async def dialectic_node(state: LegalCaseState):
    arguer = DialecticArguer()
    meta = dict(state.get("metadata") or {})
    foci = list(state.get("dispute_foci") or [])
    user_q = meta.get("user_question", "")
    ev_items = state.get("evidence_items", [])
    ev_summary = "\n".join(
        f"- {e.title}: {e.submission_status} (效力: {e.authenticity_level})"
        for e in ev_items
    )
    history = list(state.get("dialectic_history") or [])
    targets = _select_dialectic_foci(foci, state.get("active_focus_id"), history)
    new_turns = []
    for focus in targets:
        turn, usage = await arguer.aargue(
            focus,
            user_q,
            turn_index=len(history) + len(new_turns) + 1,
            evidence_summary=ev_summary,
        )
        new_turns.append(turn)
        meta = _merge_usage(meta, usage)

    return {
        "dialectic_history": history + new_turns,
        "metadata": meta,
        "current_step": "DIALECTIC",
    }


async def gate_node(state: LegalCaseState):
    gate = LegalLogicGate()
    eval_res = gate.evaluate(state)
    if not eval_res.passed:
        return {
            "error_log": eval_res.reason,
            "current_step": "GATE_FAIL",
        }
    return {
        "error_log": None,
        "current_step": "GATE_PASS",
    }


async def human_evidence_node(state: LegalCaseState):
    """人工介入节点：主动挂起图执行，请用户补充缺失证据或确认跳过"""
    meta = dict(state.get("metadata") or {})
    missing = list(state.get("missing_evidence") or [])
    error_log = state.get("error_log")

    risk_reason = str(error_log or "存在缺失证据，需要人工补充或确认跳过")
    summary = (
        f"缺失证据: {', '.join(str(m) for m in missing)}"
        if missing
        else "请补充提交上述缺失证据内容（或输入“跳过”直接基于当前材料出具法官心证）。"
    )
    approval_payload = human_gate.build_graph_payload(
        "legal_missing_evidence",
        risk_reason=risk_reason,
        summary=summary,
    )
    prompt_payload = {
        **approval_payload.model_dump(),
        "type": "EVIDENCE_SUPPLEMENT_REQUIRED",
        "error_log": error_log,
        "missing_evidence": missing,
        "message": "请补充提交上述缺失证据内容（或输入“跳过”直接基于当前材料出具法官心证）。",
    }
    raw_resume = interrupt(prompt_payload)
    principal = principal_context.get()
    decision = human_gate.evaluate_graph_resume(approval_payload, raw_resume, principal=principal)

    meta["hitl_round"] = int(meta.get("hitl_round", 0)) + 1
    meta["hitl_decision"] = decision.model_dump()

    if decision.timed_out:
        meta["hitl_bypassed"] = False
        return {
            "metadata": meta,
            "is_awaiting_human": False,
            "current_step": "HUMAN_TIMED_OUT",
        }

    if principal is None or not human_gate.has_sufficient_role(principal.role, approval_payload.min_role):
        meta["hitl_bypassed"] = False
        return {
            "metadata": meta,
            "is_awaiting_human": False,
            "current_step": "HUMAN_REJECTED",
        }

    user_reply = (
        str(raw_resume.get("note") or raw_resume.get("decision_note") or raw_resume.get("reply") or "")
        if isinstance(raw_resume, dict)
        else str(raw_resume or "")
    ).strip()

    if not user_reply or any(k in user_reply for k in _SKIP_HINTS):
        meta["hitl_bypassed"] = True
        return {
            "metadata": meta,
            "is_awaiting_human": False,
            "current_step": "HUMAN_SKIPPED",
        }

    lower_reply = user_reply.lower()
    explicit_reject = (
        (isinstance(raw_resume, bool) and raw_resume is False)
        or (isinstance(raw_resume, dict) and raw_resume.get("approved") is False)
        or lower_reply in {"reject", "rejected", "deny", "denied", "cancel", "abort", "no", "false", "0"}
        or any(k in user_reply for k in ("拒绝", "驳回", "不同意", "取消"))
    )
    if explicit_reject:
        meta["hitl_bypassed"] = False
        return {
            "metadata": meta,
            "is_awaiting_human": False,
            "current_step": "HUMAN_REJECTED",
        }

    prev_q = meta.get("user_question", "")
    meta["user_question"] = f"{prev_q}\n\n【当事人补充举证/陈述】：{user_reply}".strip()
    meta["hitl_bypassed"] = False
    return {
        "metadata": meta,
        "is_awaiting_human": False,
        "current_step": "HUMAN_RESUMED",
    }


async def reporter_node(state: LegalCaseState):
    adjudicator = JudgeAdjudicator()
    meta = dict(state.get("metadata") or {})
    user_role = meta.get("user_role", "judge")
    cause = meta.get("cause", "民间借贷纠纷")
    user_q = meta.get("user_question", "")
    metrics = dict(state.get("structured_metrics") or {})
    quant_summary = build_quantitative_summary(cause, metrics)
    proc_md, proc_data = build_procedural_and_guarantee_advisory(cause, user_q, metrics)
    combined_quant = "\n\n".join(part for part in (quant_summary, proc_md) if part)
    ledger = list(state.get("citation_ledger") or [])
    disposition, usage = await adjudicator.aadjudicate(
        state.get("dialectic_history", []),
        user_question=user_q,
        cause_of_action=cause,
        evidence_items=state.get("evidence_items", []),
        gate_error=state.get("error_log"),
        user_role=user_role,
        citation_ledger=ledger,
        quantitative_summary=combined_quant,
    )
    if quant_summary and "确定性司法定量测算清单" not in disposition:
        disposition = f"{disposition.rstrip()}\n\n{quant_summary}"
    if proc_md and "程序管辖与主管核验" not in disposition and "保证责任与担保决议核验" not in disposition:
        disposition = f"{disposition.rstrip()}\n\n{proc_md}"
    verified_disposition, audit = audit_and_append_citations(
        disposition, ledger, contract_date=metrics.get("contract_date")
    )
    quality = hybrid_legal_judge.score_deterministic(
        verified_disposition, citation_ledger=ledger, contract_date=metrics.get("contract_date")
    )
    meta = _merge_usage(meta, usage)
    meta["citation_audit"] = audit.model_dump()
    meta["procedural_advisory"] = proc_data
    meta["quality_score"] = quality.model_dump()
    return {
        "final_disposition": verified_disposition,
        "metadata": meta,
        "current_step": "REPORTER",
    }


def _needs_human_evidence(state: LegalCaseState) -> bool:
    meta = state.get("metadata") or {}
    if meta.get("hitl_bypassed") or int(meta.get("hitl_round", 0)) >= 1:
        return False
    if state.get("current_step") == "GATE_FAIL":
        return True
    ev_items = state.get("evidence_items", [])
    missing = state.get("missing_evidence", [])
    has_verified = any(
        (e.submission_status if hasattr(e, "submission_status") else e.get("submission_status")) == "已提交原件/核验"
        for e in ev_items
    )
    # 若没有任何已核验原件，且存在明确待补充凭证，则主动挂起提示用户补证
    return (not has_verified) and len(missing) > 0


def build_legal_graph(checkpointer: Optional[Any] = None, enable_hitl: bool = False):
    wf = StateGraph(LegalCaseState)
    wf.add_node("ALIGNER", aligner_node)
    wf.add_node("PLANNER", planner_node)
    wf.add_node("DIALECTIC", dialectic_node)
    wf.add_node("GATE", gate_node)
    wf.add_node("REPORTER", reporter_node)

    wf.set_entry_point("ALIGNER")
    wf.add_edge("ALIGNER", "PLANNER")
    wf.add_edge("PLANNER", "DIALECTIC")
    wf.add_edge("DIALECTIC", "GATE")

    if enable_hitl:
        wf.add_node("HUMAN_EVIDENCE", human_evidence_node)
        wf.add_conditional_edges(
            "GATE",
            lambda s: "HUMAN_EVIDENCE" if _needs_human_evidence(s) else "REPORTER",
            {"HUMAN_EVIDENCE": "HUMAN_EVIDENCE", "REPORTER": "REPORTER"},
        )
        wf.add_conditional_edges(
            "HUMAN_EVIDENCE",
            lambda s: "REPORTER" if s.get("current_step") == "HUMAN_SKIPPED" else "ALIGNER",
            {"ALIGNER": "ALIGNER", "REPORTER": "REPORTER"},
        )
    else:
        wf.add_edge("GATE", "REPORTER")

    wf.add_edge("REPORTER", END)

    return wf.compile(checkpointer=checkpointer)
