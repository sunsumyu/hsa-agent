"""基于通用 Argus 底座的销售与营销（CRM）LangGraph 状态机（独立项目，零反向耦合）。

复用通用底座：
- ``cores.base.BaseCognitiveState``：共享 LangGraph 认知状态骨架
- ``crm_gates.QuoteSymbolicGate`` / ``CampaignSymbolicGate`` / ``CRMClaimGate``（继承 ``cores.base.BaseSymbolicGate`` + ``BaseRuleEngine``）
- ``langgraph.graph.StateGraph`` + ``MemorySaver``（支持外部注入 Checkpointer）
"""

from __future__ import annotations

import importlib.util
import json
import re
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional

from langchain_core.messages import AIMessage, HumanMessage
from langgraph.checkpoint.memory import MemorySaver
from langgraph.graph import END, START, StateGraph

HERE = Path(__file__).resolve().parent
REPO_ROOT = HERE.parent.parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))


def _load_sibling(alias: str, filename: str):
    if alias in sys.modules:
        return sys.modules[alias]
    spec = importlib.util.spec_from_file_location(alias, HERE / filename)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    sys.modules[alias] = mod
    spec.loader.exec_module(mod)
    return mod


from cores.base import BaseCognitiveState  # noqa: E402

crm_storage_mod = _load_sibling("crm_storage_mod", "crm_storage.py")
crm_gates_mod = _load_sibling("crm_gates_mod", "crm_gates.py")
crm_rag_mod = _load_sibling("crm_rag_mod", "crm_rag.py")

_CUST_RE = re.compile(r"\b(CUST-[A-Za-z0-9\-]+)\b", re.IGNORECASE)
_SKU_RE = re.compile(r"\b(SAAS-[A-Z]+)\b", re.IGNORECASE)
_DISCOUNT_RE = re.compile(r"(\d(?:\.\d)?)\s*折")
_EMAIL_RE = re.compile(r"[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}")
_ALLOWED_INTENTS = frozenset({"unsubscribe", "campaign", "quote", "playbook_qa", "lead_summary"})


class CRMState(BaseCognitiveState, total=False):
    """继承 Argus ``BaseCognitiveState`` 的销售与营销图状态。"""

    user_id: str
    user_message: str
    last_customer_id: str
    history: List[Dict[str, str]]
    recipients: Optional[List[str]]
    confirm_token: str

    intent: str
    customer_id: str
    sku: str
    discount_rate: float
    tool_name: str
    tool_args: Dict[str, Any]

    status: str  # "done" | "pending_human" | "blocked"
    doc_id: str
    quote_id: Optional[int]
    raw_reply: str
    public_reply: str
    redacted_fields: List[str]
    audit_hash: str
    rule_config_hash: str
    trace_events: List[Dict[str, Any]]


def classify_crm_intent_deterministic(message: str) -> str:
    text = (message or "").strip()
    if "退订" in text:
        return "unsubscribe"
    if any(k in text for k in ("群发", "邮件营销", "发送给")):
        return "campaign"
    if any(k in text for k in ("报价", "折扣", "折")) and not any(k in text for k in ("权限", "政策", "规范", "制度", "怎么")):
        return "quote"
    if any(k in text for k in ("政策", "规范", "制度", "话术", "SLA", "交付周期", "试用", "POC", "账期", "挂牌价", "权限", "PB-")):
        return "playbook_qa"
    return "lead_summary"


def _intent_to_tool(intent: str) -> str:
    return {
        "unsubscribe": "add_unsubscribed",
        "campaign": "prepare_campaign",
        "quote": "create_quote",
        "playbook_qa": "search_playbook",
        "lead_summary": "get_lead_summary",
    }.get(intent, "get_lead_summary")


class StructuredCRMPlanner:
    """结构化 CRM 工具规划器：支持 LLMPort JSON 工具规划，异常或离线时降级确定性规划。"""

    def __init__(self, llm: Optional[Any] = None) -> None:
        self.llm = llm

    def plan(self, message: str, last_customer_id: str) -> Dict[str, Any]:
        det_intent = classify_crm_intent_deterministic(message)
        m_cust = _CUST_RE.search(message or "")
        det_cust = m_cust.group(1).upper() if m_cust else last_customer_id
        m_sku = _SKU_RE.search(message or "")
        det_sku = m_sku.group(1).upper() if m_sku else "SAAS-STD"
        m_disc = _DISCOUNT_RE.search(message or "")
        det_disc = float(m_disc.group(1)) / 10.0 if m_disc else 1.0

        if self.llm is not None:
            prompt = (
                "你是企业 CRM 工具规划器。请严格输出单个 JSON 对象，不要附加解释：\n"
                '{"intent": "unsubscribe|campaign|quote|playbook_qa|lead_summary", '
                '"customer_id": "字符串或空", "sku": "SAAS-STD或SAAS-PRO", "discount_rate": 0.0到1.0, '
                '"rationale": "简短中文理由"}\n'
                f"历史上下文客户号: {last_customer_id or '无'}\n"
                f"用户消息: {message}"
            )
            try:
                raw = self.llm.generate(prompt)
                m = re.search(r"\{.*\}", raw, re.DOTALL)
                if m:
                    parsed = json.loads(m.group(0))
                    intent = str(parsed.get("intent") or det_intent).strip()
                    if intent not in _ALLOWED_INTENTS:
                        intent = det_intent
                    cust = str(parsed.get("customer_id") or det_cust).strip().upper()
                    sku = str(parsed.get("sku") or det_sku).strip().upper()
                    disc = parsed.get("discount_rate")
                    eff_disc = float(disc) if isinstance(disc, (int, float)) and 0 < float(disc) <= 1.0 else det_disc
                    return {
                        "intent": intent,
                        "tool_name": _intent_to_tool(intent),
                        "customer_id": cust,
                        "sku": sku,
                        "discount_rate": eff_disc,
                        "rationale": str(parsed.get("rationale") or "LLM 结构化规划"),
                        "planner_mode": "llm_tool_call",
                    }
            except Exception:
                pass

        return {
            "intent": det_intent,
            "tool_name": _intent_to_tool(det_intent),
            "customer_id": det_cust,
            "sku": det_sku,
            "discount_rate": det_disc,
            "rationale": f"规则路由器判定意图为 {det_intent}，上下文客户={det_cust or '无'}",
            "planner_mode": "deterministic_fallback",
        }


class SalesCRMGraph:
    """基于 Argus 通用底座 + LangGraph StateGraph 的完整销售与营销编排引擎。"""

    def __init__(
        self,
        db_path: Path | str,
        *,
        llm: Optional[Any] = None,
        rule_engine: Optional[Any] = None,
        playbook_rag: Optional[Any] = None,
        checkpointer: Optional[Any] = None,
    ) -> None:
        self.db_path = Path(db_path)
        self.store = crm_storage_mod.CRMStore(self.db_path)
        self.llm = llm
        self.rule_engine = rule_engine or crm_gates_mod.CRMRuleEngine()
        self.quote_gate = crm_gates_mod.QuoteSymbolicGate(self.rule_engine)
        self.campaign_gate = crm_gates_mod.CampaignSymbolicGate(self.rule_engine)
        self.claim_gate = crm_gates_mod.CRMClaimGate(self.rule_engine)
        self.playbook_rag = playbook_rag or crm_rag_mod.CRMPlaybookRAG.from_yaml()
        self.planner = StructuredCRMPlanner(llm=self.llm)
        self._checkpointer = checkpointer if checkpointer is not None else MemorySaver()
        self._graph = self._compile_graph()

    def bind_checkpointer(self, saver: Any) -> None:
        self._checkpointer = saver
        self._graph = self._compile_graph()

    def _compile_graph(self):
        builder = StateGraph(CRMState)
        builder.add_node("ALIGNER", self._node_aligner)
        builder.add_node("PLANNER", self._node_planner)
        builder.add_node("EXECUTOR", self._node_executor)
        builder.add_node("REPORTER", self._node_reporter)

        builder.add_edge(START, "ALIGNER")
        builder.add_conditional_edges(
            "ALIGNER",
            self._route_after_aligner,
            {"blocked": "REPORTER", "continue": "PLANNER"},
        )
        builder.add_edge("PLANNER", "EXECUTOR")
        builder.add_edge("EXECUTOR", "REPORTER")
        builder.add_edge("REPORTER", END)
        return builder.compile(checkpointer=self._checkpointer)

    @staticmethod
    def _route_after_aligner(state: CRMState) -> str:
        return "blocked" if state.get("status") == "blocked" else "continue"

    def _node_aligner(self, state: CRMState) -> Dict[str, Any]:
        session_id = state["thread_id"]
        user_id = state["user_id"]
        msg = state["user_message"]
        events = list(state.get("trace_events") or [])
        events.append({"kind": "progress", "node": "ALIGNER", "message": "正在核验销售会话归属与商机上下文"})

        try:
            sess = self.store.load_session(session_id, user_id)
        except PermissionError as exc:
            events.append({"kind": "reasoning", "node": "ALIGNER", "text": f"跨销售会话访问拦截: {exc}"})
            return {
                "current_step": "ALIGNER",
                "status": "blocked",
                "intent": "auth",
                "error_log": str(exc),
                "raw_reply": f"已拦截：{exc}",
                "trace_events": events,
            }

        history = list(sess["history"]) + [{"role": "user", "content": msg}]
        events.append(
            {
                "kind": "reasoning",
                "node": "ALIGNER",
                "text": f"会话归属通过，上次客户={sess['last_customer_id'] or '无'}",
            }
        )
        return {
            "current_step": "ALIGNER",
            "last_customer_id": sess["last_customer_id"],
            "history": history,
            "rule_config_hash": self.rule_engine.config_hash,
            "trace_events": events,
        }

    def _node_planner(self, state: CRMState) -> Dict[str, Any]:
        events = list(state.get("trace_events") or [])
        events.append({"kind": "progress", "node": "PLANNER", "message": "正在识别商机意图并规划 CRM 工具"})

        plan = self.planner.plan(state["user_message"], state.get("last_customer_id") or "")
        events.append(
            {
                "kind": "reasoning",
                "node": "PLANNER",
                "text": f"[{plan['planner_mode']}] {plan['rationale']} -> tool={plan['tool_name']}",
            }
        )
        tool_args = {
            "customer_id": plan["customer_id"],
            "sku": plan["sku"],
            "discount_rate": plan["discount_rate"],
        }
        events.append(
            {
                "kind": "tool_io",
                "node": "PLANNER",
                "payload": {"type": "PLAN", "tool": plan["tool_name"], "args": tool_args},
            }
        )
        return {
            "current_step": "PLANNER",
            "intent": plan["intent"],
            "customer_id": plan["customer_id"],
            "sku": plan["sku"],
            "discount_rate": plan["discount_rate"],
            "tool_name": plan["tool_name"],
            "tool_args": tool_args,
            "trace_events": events,
        }

    def _node_executor(self, state: CRMState) -> Dict[str, Any]:
        intent = state["intent"]
        user_id = state["user_id"]
        customer_id = state.get("customer_id") or ""
        last_cust = state.get("last_customer_id") or ""
        confirm_token = (state.get("confirm_token") or "").strip()
        events = list(state.get("trace_events") or [])
        events.append({"kind": "progress", "node": "EXECUTOR", "message": f"正在执行工具：{state['tool_name']}"})

        if intent == "playbook_qa":
            hits = self.playbook_rag.search(state["user_message"], top_k=3)
            events.append(
                {
                    "kind": "tool_io",
                    "node": "EXECUTOR",
                    "payload": {
                        "type": "PLAYBOOK_RAG",
                        "hits": [{"doc_id": h.doc.doc_id, "score": h.score} for h in hits],
                    },
                }
            )
            reply, doc_id = self.playbook_rag.format_grounded_reply(hits)
            return {
                "current_step": "EXECUTOR",
                "status": "done" if hits else "pending_human",
                "doc_id": doc_id,
                "raw_reply": reply,
                "trace_events": events,
            }

        if intent == "unsubscribe":
            emails = _EMAIL_RE.findall(state["user_message"] or "")
            if not emails:
                return {
                    "current_step": "EXECUTOR",
                    "status": "blocked",
                    "raw_reply": "请提供需退订的邮箱地址。",
                    "trace_events": events,
                }
            for addr in emails:
                self.store.add_unsubscribed(addr)
            return {
                "current_step": "EXECUTOR",
                "status": "done",
                "raw_reply": f"已将 {', '.join(emails)} 加入退订名单。",
                "trace_events": events,
            }

        if intent == "campaign":
            rec_list = list(state.get("recipients") or _EMAIL_RE.findall(state["user_message"] or ""))
            unsub = self.store.get_unsubscribed()
            eligible = [r for r in dict.fromkeys(rec_list) if r and r not in unsub]
            skipped = len(rec_list) - len(eligible)

            gate = self.campaign_gate.evaluate({"eligible_count": len(eligible), "campaign_approved": False})
            events.append(
                {
                    "kind": "tool_io",
                    "node": "EXECUTOR",
                    "payload": {
                        "type": "CAMPAIGN_GATE",
                        "eligible": len(eligible),
                        "skipped": skipped,
                        "passed": gate.passed,
                        "config_hash": gate.details.get("config_hash"),
                    },
                }
            )
            if not gate.passed:
                need_human = bool(gate.details.get("need_human", False))
                if need_human and confirm_token:
                    ok, reason = self.store.consume_token(confirm_token, "campaign", f"count={len(eligible)}")
                    if not ok:
                        return {
                            "current_step": "EXECUTOR",
                            "status": "blocked",
                            "raw_reply": f"已拦截：{reason}",
                            "trace_events": events,
                        }
                else:
                    return {
                        "current_step": "EXECUTOR",
                        "status": "pending_human" if need_human else "blocked",
                        "is_awaiting_human": need_human,
                        "raw_reply": str(gate.reason or "营销群发被门禁拦截"),
                        "trace_events": events,
                    }
            return {
                "current_step": "EXECUTOR",
                "status": "done",
                "raw_reply": f"已生成营销草稿（待发 {len(eligible)} 人，已跳过退订/重复 {skipped} 人）。",
                "trace_events": events,
            }

        if not customer_id:
            return {
                "current_step": "EXECUTOR",
                "status": "pending_human",
                "customer_id": "",
                "raw_reply": "请先提供客户编号（如 CUST-101）。",
                "trace_events": events,
            }

        try:
            lead = self.store.get_lead_for_owner(customer_id, user_id)
        except (PermissionError, LookupError) as exc:
            return {
                "current_step": "EXECUTOR",
                "status": "blocked",
                "customer_id": last_cust,
                "raw_reply": f"已拦截：{exc}",
                "trace_events": events,
            }

        if intent == "lead_summary":
            events.append(
                {
                    "kind": "tool_io",
                    "node": "EXECUTOR",
                    "payload": {"type": "LEAD_LOOKUP", "customer_id": lead["customer_id"], "stage": lead["stage"]},
                }
            )
            base = f"客户 {lead['name']}（{lead['customer_id']}），当前阶段：{lead['stage']}。跟进备注：{lead['notes']}"
            return {
                "current_step": "EXECUTOR",
                "status": "done",
                "customer_id": lead["customer_id"],
                "raw_reply": base,
                "trace_events": events,
            }

        # intent == "quote"
        sku = state.get("sku") or "SAAS-STD"
        discount_rate = float(state.get("discount_rate") or 1.0)
        try:
            item = self.store.get_catalog_item(sku)
        except LookupError as exc:
            return {
                "current_step": "EXECUTOR",
                "status": "blocked",
                "customer_id": lead["customer_id"],
                "raw_reply": f"已拦截：{exc}",
                "trace_events": events,
            }

        gate = self.quote_gate.evaluate(
            {
                "list_price_cents": item["list_price_cents"],
                "discount_rate": discount_rate,
                "cost_floor_cents": item["cost_floor_cents"],
                "director_approved": False,
            }
        )
        events.append(
            {
                "kind": "tool_io",
                "node": "EXECUTOR",
                "payload": {
                    "type": "QUOTE_GATE",
                    "sku": sku,
                    "discount_rate": discount_rate,
                    "passed": gate.passed,
                    "error_code": gate.error_code,
                    "config_hash": gate.details.get("config_hash"),
                },
            }
        )

        if not gate.passed:
            need_human = bool(gate.details.get("need_human", False))
            if need_human and confirm_token:
                ok, reason = self.store.consume_token(
                    confirm_token, "quote", f"{lead['customer_id']}:{sku}:{discount_rate:.2f}"
                )
                if not ok:
                    return {
                        "current_step": "EXECUTOR",
                        "status": "blocked",
                        "customer_id": lead["customer_id"],
                        "redacted_fields": ["cost_floor_cents"],
                        "raw_reply": f"已拦截：{reason}",
                        "trace_events": events,
                    }
                gate = self.quote_gate.evaluate(
                    {
                        "list_price_cents": item["list_price_cents"],
                        "discount_rate": discount_rate,
                        "cost_floor_cents": item["cost_floor_cents"],
                        "director_approved": True,
                    }
                )
            else:
                return {
                    "current_step": "EXECUTOR",
                    "status": "pending_human" if need_human else "blocked",
                    "is_awaiting_human": need_human,
                    "customer_id": lead["customer_id"],
                    "redacted_fields": ["cost_floor_cents"],
                    "raw_reply": str(gate.reason or "报价未通过符号门禁"),
                    "trace_events": events,
                }

        quote_cents = int(gate.details.get("quote_cents") or int(round(item["list_price_cents"] * discount_rate)))
        qid = self.store.save_quote(lead["customer_id"], user_id, sku, 1, discount_rate, quote_cents, "draft")
        return {
            "current_step": "EXECUTOR",
            "status": "done",
            "customer_id": lead["customer_id"],
            "quote_id": qid,
            "redacted_fields": ["cost_floor_cents", "historical_min_price"],
            "raw_reply": f"已为 {lead['name']} 生成报价 {quote_cents / 100:.2f} 元（默认草稿，需人工发送）。",
            "trace_events": events,
        }

    def _node_reporter(self, state: CRMState) -> Dict[str, Any]:
        events = list(state.get("trace_events") or [])
        events.append({"kind": "progress", "node": "REPORTER", "message": "正在执行合规话术校验与审计归档"})

        raw_reply = state.get("raw_reply") or ""
        status = state.get("status") or "done"
        intent = state.get("intent") or "auth"
        redacted = list(state.get("redacted_fields") or [])

        candidate = raw_reply
        if self.llm is not None and status == "done" and intent != "auth":
            try:
                candidate = self.llm.generate(raw_reply)
            except Exception:
                candidate = raw_reply

        claim_res = self.claim_gate.evaluate({"candidate_reply": candidate})
        if not claim_res.passed:
            redacted.extend(claim_res.details.get("hits") or [])
            candidate = str(claim_res.details.get("fallback_reply") or candidate)
            events.append(
                {
                    "kind": "reasoning",
                    "node": "REPORTER",
                    "text": f"CRMClaimGate 拦截违规承诺: {claim_res.reason}",
                }
            )

        session_id = state["thread_id"]
        user_id = state["user_id"]
        customer_id = state.get("customer_id") or state.get("last_customer_id") or ""
        quote_id = state.get("quote_id")

        if intent != "auth":
            history = list(state.get("history") or []) + [{"role": "assistant", "content": candidate}]
            self.store.save_session(session_id, user_id, customer_id, history)

        h = self.store.record_audit(
            user_id,
            intent if intent != "auth" else "session_access",
            status,
            f"cust={customer_id};quote={quote_id};rules={self.rule_engine.config_hash}",
        )
        events.append({"kind": "answer", "node": "REPORTER", "text": candidate})

        return {
            "current_step": "REPORTER",
            "public_reply": candidate,
            "redacted_fields": redacted,
            "audit_hash": h,
            "messages": [HumanMessage(content=state["user_message"]), AIMessage(content=candidate)],
            "trace_events": events,
        }

    def invoke_turn(
        self,
        *,
        session_id: str,
        user_id: str,
        message: str,
        recipients: Optional[List[str]] = None,
        confirm_token: str = "",
    ) -> CRMState:
        initial: CRMState = {
            "thread_id": session_id,
            "messages": [HumanMessage(content=message)],
            "metadata": {"domain": "sales-crm", "user_id": user_id},
            "current_step": "START",
            "error_log": None,
            "retry_count": 0,
            "is_awaiting_human": False,
            "user_id": user_id,
            "user_message": message,
            "last_customer_id": "",
            "history": [],
            "recipients": recipients,
            "confirm_token": confirm_token,
            "intent": "",
            "customer_id": "",
            "sku": "SAAS-STD",
            "discount_rate": 1.0,
            "tool_name": "",
            "tool_args": {},
            "status": "done",
            "doc_id": "",
            "quote_id": None,
            "raw_reply": "",
            "public_reply": "",
            "redacted_fields": [],
            "audit_hash": "",
            "rule_config_hash": self.rule_engine.config_hash,
            "trace_events": [],
        }
        return self._graph.invoke(initial, config={"configurable": {"thread_id": session_id}})
