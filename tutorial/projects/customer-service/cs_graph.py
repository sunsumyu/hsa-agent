"""基于通用 Argus 底座的客服与售后 LangGraph 状态机（独立项目，零反向耦合）。

复用通用底座：
- ``cores.base.BaseCognitiveState``：共享 LangGraph 认知状态骨架
- ``cs_gates.RefundSymbolicGate`` / ``ReplyPromiseGate``（继承 ``cores.base.BaseSymbolicGate`` + ``BaseRuleEngine``）
- ``langgraph.graph.StateGraph`` + ``MemorySaver``（支持外部注入 Checkpointer）
"""

from __future__ import annotations

import json
import re
import sqlite3
import sys
from contextlib import closing
from datetime import date
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from langchain_core.messages import AIMessage, HumanMessage
from langgraph.checkpoint.memory import MemorySaver
from langgraph.graph import END, START, StateGraph

HERE = Path(__file__).resolve().parent
REPO_ROOT = HERE.parent.parent.parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from cores.base import BaseCognitiveState  # noqa: E402

import audit_trail  # noqa: E402
import handoff  # noqa: E402
import plugin as refund_plugin  # noqa: E402
from cs_gates import (  # noqa: E402
    CustomerServiceRuleEngine,
    RefundSymbolicGate,
    ReplyPromiseGate,
)
from policy_rag import PolicyRAGIndex  # noqa: E402
from storage import SessionStore, SQLiteOrderAdapter, TicketStore  # noqa: E402

_ORDER_ID_RE = re.compile(
    r"(?<![A-Za-z0-9])((?:ORD|PAY)-[A-Za-z0-9\-]+|(?:BIZ)?DEMO\d+|\d{14,20})(?![A-Za-z0-9])",
    re.IGNORECASE,
)
_CITE_TAG_RE = re.compile(r"\s*\[CITE:[^\]]+\]")
_INTERNAL_POLICY_PREFIX_RE = re.compile(r"（(P-[A-Z0-9\-]+)\s*·\s*([^）]+)）")
_STATUS_CN = {
    "pending_pay": "待付款",
    "paid_unshipped": "待发货",
    "paid": "已支付",
    "shipped": "已发货",
    "delivered": "已完成",
    "closed": "已关闭",
    "invalid": "无效订单",
    "refunded": "已退款",
}


def _status_to_cn(status: str) -> str:
    return _STATUS_CN.get(str(status or "").strip().lower(), str(status or "未知"))


def _strip_internal_citation_tags(text: str) -> Tuple[str, List[str]]:
    """剥离客户可见文本中的 ``[CITE:P-xxx]`` 与内部条款编号 ``P-XXX``。"""
    stripped: List[str] = []
    out = text or ""
    if _CITE_TAG_RE.search(out):
        out = _CITE_TAG_RE.sub("", out)
        stripped.append("cite_tag")
    if _INTERNAL_POLICY_PREFIX_RE.search(out):
        out = _INTERNAL_POLICY_PREFIX_RE.sub(r"《\2》", out)
        stripped.append("policy_id")
    return out.strip(), stripped
_AMOUNT_YUAN_RE = re.compile(r"(\d+(?:\.\d{1,2})?)\s*元")
_ALLOWED_INTENTS = frozenset({"escalate", "policy_qa", "refund", "logistics", "order_query", "return_status"})
_PLACEHOLDER_ORDER_IDS = frozenset({"X", "XX", "XXX", "XXXX", "TEST", "NULL", "NONE", "N/A", "未知", "无"})


class CustomerServiceState(BaseCognitiveState, total=False):
    """继承 Argus ``BaseCognitiveState`` 的客服与售后图状态。"""

    user_id: str
    user_message: str
    last_order_id: str
    history: List[Dict[str, str]]
    idempotency_key: str
    confirm_token: str
    reason_type: str
    today_iso: str

    intent: str
    order_id: str
    refund_cents: int
    tool_name: str
    tool_args: Dict[str, Any]
    tool_result: Dict[str, Any]

    status: str  # "done" | "pending_human" | "blocked"
    policy_id: str
    ticket_payload: Optional[Dict[str, Any]]
    ticket_id: Optional[int]
    raw_reply: str
    public_reply: str
    redacted_fields: List[str]
    audit_hash: str
    rule_config_hash: str

    # 供 EgressGate 分级放行的节点追踪事件（普通用户看不到 REASONING / TOOL_IO）
    trace_events: List[Dict[str, Any]]


def classify_intent_deterministic(message: str) -> str:
    """确定性意图分类（离线可用，优先区分政策咨询与实际退款动作）。"""
    text = (message or "").strip()
    if any(k in text for k in ("人工", "投诉", "经理", "转接")):
        return "escalate"
    if any(k in text for k in ("退货进度", "退款进度", "售后进度", "审核状态", "退到哪", "退货审核", "退款状态")):
        return "return_status"
    if any(k in text for k in ("政策", "几天", "多久", "能不能", "可以申请", "条件", "规则", "运费", "发票", "换货")):
        return "policy_qa"
    if any(k in text for k in ("退款", "退了", "再退", "退它", "退货", "帮我退", "赔")):
        return "refund"
    if any(k in text for k in ("物流", "快递", "到哪", "发货", "签收")):
        return "logistics"
    if _ORDER_ID_RE.search(text) or any(k in text for k in ("订单", "这单", "余额", "查一下")):
        return "order_query"
    return "policy_qa"


def extract_order_id(message: str, last_order_id: str) -> str:
    m = _ORDER_ID_RE.search(message or "")
    if m:
        return m.group(1).upper()
    if any(k in (message or "") for k in ("它", "这单", "刚才", "该订单", "这个订单")):
        return last_order_id
    return ""


def extract_refund_cents(message: str, default_cents: int = 0) -> int:
    m = _AMOUNT_YUAN_RE.search(message or "")
    if m:
        return int(round(float(m.group(1)) * 100))
    return default_cents


def _intent_to_tool(intent: str) -> str:
    return {
        "escalate": "create_handoff_ticket",
        "policy_qa": "search_policy",
        "order_query": "get_order",
        "logistics": "get_order",
        "return_status": "get_return_status",
        "refund": "execute_refund",
    }.get(intent, "search_policy")


class StructuredToolPlanner:
    """结构化工具调用规划器：接入 LLMPort 时输出 JSON 工具计划，否则走确定性兜底。"""

    def __init__(self, llm: Optional[Any] = None) -> None:
        self.llm = llm

    def plan(self, message: str, last_order_id: str, default_reason_type: str) -> Dict[str, Any]:
        det_intent = classify_intent_deterministic(message)
        det_order_id = extract_order_id(message, last_order_id)
        det_cents = extract_refund_cents(message, default_cents=0)
        det_reason = "quality" if any(k in (message or "") for k in ("质量", "破损", "坏了", "故障")) else default_reason_type

        if self.llm is not None:
            prompt = (
                "你是客服工具规划器。请严格输出单个 JSON 对象，不要附加解释：\n"
                '{"intent": "escalate|policy_qa|refund|logistics|order_query|return_status", '
                '"order_id": "字符串或空", "refund_yuan": 数字或0, "reason_type": "no_reason|quality", '
                '"rationale": "简短中文理由"}\n'
                f"历史上下文订单号: {last_order_id or '无'}\n"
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
                    raw_oid = str(parsed.get("order_id") or "").strip().upper()
                    # 防幻觉与占位符拦截：过滤 xxx/test/无 等占位词，且必须出现在用户消息或指代消解中
                    if raw_oid in _PLACEHOLDER_ORDER_IDS:
                        order_id = det_order_id
                    elif raw_oid and (raw_oid in (message or "").upper() or raw_oid == det_order_id):
                        order_id = raw_oid
                    else:
                        order_id = det_order_id
                    yuan = parsed.get("refund_yuan")
                    cents = int(round(float(yuan) * 100)) if isinstance(yuan, (int, float)) and yuan > 0 else det_cents
                    reason = str(parsed.get("reason_type") or det_reason).strip()
                    if reason not in ("no_reason", "quality"):
                        reason = det_reason
                    return {
                        "intent": intent,
                        "tool_name": _intent_to_tool(intent),
                        "order_id": order_id,
                        "refund_cents": cents,
                        "reason_type": reason,
                        "rationale": str(parsed.get("rationale") or "LLM 结构化规划"),
                        "planner_mode": "llm_tool_call",
                    }
            except Exception:
                pass

        return {
            "intent": det_intent,
            "tool_name": _intent_to_tool(det_intent),
            "order_id": det_order_id,
            "refund_cents": det_cents,
            "reason_type": det_reason,
            "rationale": f"规则路由器判定意图为 {det_intent}，指代消解订单号={det_order_id or '无'}",
            "planner_mode": "deterministic_fallback",
        }


def _init_refund_ledger(db_path: Path) -> None:
    refund_plugin.init_store(db_path)
    with closing(sqlite3.connect(db_path)) as conn:
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS refund_ledger (
                idempotency_key TEXT PRIMARY KEY,
                order_id TEXT NOT NULL,
                refund_cents INTEGER NOT NULL
            )
            """
        )
        conn.commit()


class CustomerServiceGraph:
    """基于 Argus 通用底座 + LangGraph StateGraph 的完整客服编排引擎。"""

    def __init__(
        self,
        db_path: Path | str,
        *,
        llm: Optional[Any] = None,
        order_adapter: Optional[Any] = None,
        rule_engine: Optional[CustomerServiceRuleEngine] = None,
        policy_rag: Optional[PolicyRAGIndex] = None,
        checkpointer: Optional[Any] = None,
    ) -> None:
        self.db_path = Path(db_path)
        self.orders = order_adapter if order_adapter is not None else SQLiteOrderAdapter(self.db_path)
        self.tickets = TicketStore(self.db_path)
        self.sessions = SessionStore(self.db_path)
        self.llm = llm
        self.rule_engine = rule_engine or CustomerServiceRuleEngine()
        self.refund_gate = RefundSymbolicGate(self.rule_engine)
        self.reply_gate = ReplyPromiseGate(self.rule_engine)
        self.policy_rag = policy_rag or PolicyRAGIndex.from_yaml()
        self.planner = StructuredToolPlanner(llm=self.llm)
        self._checkpointer = checkpointer if checkpointer is not None else MemorySaver()
        audit_trail.init_audit(self.db_path)
        _init_refund_ledger(self.db_path)
        self._graph = self._compile_graph()

    def bind_checkpointer(self, saver: Any) -> None:
        self._checkpointer = saver
        self._graph = self._compile_graph()

    def _compile_graph(self):
        builder = StateGraph(CustomerServiceState)
        builder.add_node("ALIGNER", self._node_aligner)
        builder.add_node("PLANNER", self._node_planner)
        builder.add_node("EXECUTOR", self._node_executor)
        builder.add_node("HUMAN_APPROVAL", self._node_human_approval)
        builder.add_node("REPORTER", self._node_reporter)

        builder.add_edge(START, "ALIGNER")
        builder.add_conditional_edges(
            "ALIGNER",
            self._route_after_aligner,
            {"blocked": "REPORTER", "continue": "PLANNER"},
        )
        builder.add_edge("PLANNER", "EXECUTOR")
        builder.add_conditional_edges(
            "EXECUTOR",
            self._route_after_executor,
            {"human": "HUMAN_APPROVAL", "report": "REPORTER"},
        )
        builder.add_edge("HUMAN_APPROVAL", "REPORTER")
        builder.add_edge("REPORTER", END)
        return builder.compile(checkpointer=self._checkpointer)

    @staticmethod
    def _route_after_aligner(state: CustomerServiceState) -> str:
        return "blocked" if state.get("status") == "blocked" else "continue"

    @staticmethod
    def _route_after_executor(state: CustomerServiceState) -> str:
        if state.get("is_awaiting_human") or state.get("ticket_payload"):
            return "human"
        return "report"

    # ── Node 1: ALIGNER ──────────────────────────────────────
    def _node_aligner(self, state: CustomerServiceState) -> Dict[str, Any]:
        session_id = state["thread_id"]
        user_id = state["user_id"]
        user_message = state["user_message"]
        events = list(state.get("trace_events") or [])
        events.append({"kind": "progress", "node": "ALIGNER", "message": "正在核验会话归属与上下文"})

        try:
            sess = self.sessions.load(session_id, user_id)
        except PermissionError as exc:
            events.append({"kind": "reasoning", "node": "ALIGNER", "text": f"跨用户会话越权拦截: {exc}"})
            return {
                "current_step": "ALIGNER",
                "status": "blocked",
                "intent": "auth",
                "error_log": str(exc),
                "raw_reply": f"已拦截：{exc}",
                "trace_events": events,
            }

        history = list(sess["history"]) + [{"role": "user", "content": user_message}]
        events.append(
            {
                "kind": "reasoning",
                "node": "ALIGNER",
                "text": f"会话归属通过，已加载 {len(sess['history'])} 条历史消息，上次订单号={sess['last_order_id'] or '无'}",
            }
        )
        return {
            "current_step": "ALIGNER",
            "last_order_id": sess["last_order_id"],
            "history": history,
            "rule_config_hash": self.rule_engine.config_hash,
            "trace_events": events,
        }

    # ── Node 2: PLANNER ──────────────────────────────────────
    def _node_planner(self, state: CustomerServiceState) -> Dict[str, Any]:
        events = list(state.get("trace_events") or [])
        events.append({"kind": "progress", "node": "PLANNER", "message": "正在识别售后意图并规划工具调用"})

        plan = self.planner.plan(
            state["user_message"],
            state.get("last_order_id") or "",
            state.get("reason_type") or "no_reason",
        )
        events.append(
            {
                "kind": "reasoning",
                "node": "PLANNER",
                "text": f"[{plan['planner_mode']}] {plan['rationale']} -> tool={plan['tool_name']}",
            }
        )
        tool_args = {
            "order_id": plan["order_id"],
            "refund_cents": plan["refund_cents"],
            "reason_type": plan["reason_type"],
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
            "order_id": plan["order_id"],
            "refund_cents": plan["refund_cents"],
            "reason_type": plan["reason_type"],
            "tool_name": plan["tool_name"],
            "tool_args": tool_args,
            "trace_events": events,
        }

    # ── Node 3: EXECUTOR ─────────────────────────────────────
    def _node_executor(self, state: CustomerServiceState) -> Dict[str, Any]:
        intent = state["intent"]
        user_id = state["user_id"]
        order_id = state.get("order_id") or ""
        last_order_id = state.get("last_order_id") or ""
        events = list(state.get("trace_events") or [])
        events.append({"kind": "progress", "node": "EXECUTOR", "message": f"正在执行工具：{state['tool_name']}"})

        if intent == "escalate":
            ticket = handoff.build_handoff_ticket(
                order_id=order_id,
                user_id=user_id,
                status="pending_human",
                reason="用户要求转接人工客服",
            )
            return {
                "current_step": "EXECUTOR",
                "status": "pending_human",
                "is_awaiting_human": True,
                "ticket_payload": ticket,
                "raw_reply": "已为您创建人工工单，客服人员将尽快跟进。",
                "trace_events": events,
            }

        if intent == "policy_qa":
            hits = self.policy_rag.search(state["user_message"], top_k=3)
            events.append(
                {
                    "kind": "tool_io",
                    "node": "EXECUTOR",
                    "payload": {
                        "type": "RAG_SEARCH",
                        "hits": [{"policy_id": h.doc.policy_id, "score": h.score} for h in hits],
                    },
                }
            )
            order_summary = ""
            resolved_oid = last_order_id
            if order_id:
                try:
                    rec = self.orders.get_order_for_user(order_id, user_id)
                    resolved_oid = rec.order_id
                    events.append(
                        {
                            "kind": "tool_io",
                            "node": "EXECUTOR",
                            "payload": {"type": "ORDER_LOOKUP", "order_id": rec.order_id, "status": rec.status},
                        }
                    )
                    order_summary = (
                        f"已为您核实订单 {rec.order_id}：当前状态为{_status_to_cn(rec.status)}，"
                        f"物流：{rec.logistics_note or '暂无更新'}，"
                        f"实付 {rec.paid_cents / 100:.2f} 元，可退余额 {rec.refundable_cents / 100:.2f} 元。"
                    )
                except (PermissionError, LookupError) as exc:
                    events.append({"kind": "reasoning", "node": "EXECUTOR", "text": f"复合查询订单拦截: {exc}"})
                    order_summary = f"订单 {order_id} 核实提示：{exc}"

            if not hits:
                fallback = "未检索到匹配的售后政策条款，请转人工客服确认。"
                return {
                    "current_step": "EXECUTOR",
                    "status": "pending_human",
                    "is_awaiting_human": False,
                    "order_id": resolved_oid,
                    "raw_reply": f"{order_summary}\n{fallback}".strip() if order_summary else fallback,
                    "trace_events": events,
                }
            reply, pid = self.policy_rag.format_customer_reply(hits)
            combined = f"{order_summary}\n\n{reply}" if order_summary else reply
            return {
                "current_step": "EXECUTOR",
                "status": "done",
                "order_id": resolved_oid,
                "policy_id": pid,
                "raw_reply": combined,
                "trace_events": events,
            }

        if not order_id:
            return {
                "current_step": "EXECUTOR",
                "status": "pending_human",
                "order_id": "",
                "raw_reply": "未识别到有效的订单号，请先提供您的订单号（例如 201809130101000001），我再帮您查询或处理。",
                "trace_events": events,
            }

        # 查询订单与归属校验
        try:
            rec = self.orders.get_order_for_user(order_id, user_id)
        except (PermissionError, LookupError) as exc:
            events.append({"kind": "reasoning", "node": "EXECUTOR", "text": f"订单访问拦截: {exc}"})
            return {
                "current_step": "EXECUTOR",
                "status": "blocked",
                "order_id": last_order_id,
                "raw_reply": f"已拦截：{exc}",
                "trace_events": events,
            }

        if intent == "return_status":
            if hasattr(self.orders, "get_return_status"):
                records = self.orders.get_return_status(rec.order_id, user_id)
                events.append(
                    {
                        "kind": "tool_io",
                        "node": "EXECUTOR",
                        "payload": {"type": "RETURN_STATUS", "order_id": rec.order_id, "count": len(records)},
                    }
                )
                if not records:
                    reply = f"已为您核实订单 {rec.order_id}（当前{_status_to_cn(rec.status)}）：暂未查询到售后退货/退款申请记录。"
                else:
                    parts = [
                        f"售后单#{r['apply_id']}：{r['status_cn']}，申请金额 {r['return_amount_yuan']:.2f} 元"
                        + (f"，原因：{r['reason']}" if r.get("reason") else "")
                        + (f"，备注：{r['handle_note']}" if r.get("handle_note") else "")
                        for r in records[:3]
                    ]
                    reply = f"已为您核实订单 {rec.order_id} 的售后进度（共 {len(records)} 条）：" + "；".join(parts) + "。"
            else:
                reply = (
                    f"已为您核实订单 {rec.order_id}：当前状态为{_status_to_cn(rec.status)}，"
                    f"已退 {rec.refunded_cents / 100:.2f} 元，可退余额 {rec.refundable_cents / 100:.2f} 元。"
                )
            return {
                "current_step": "EXECUTOR",
                "status": "done",
                "order_id": rec.order_id,
                "raw_reply": reply,
                "trace_events": events,
            }

        if intent in ("order_query", "logistics"):
            events.append(
                {
                    "kind": "tool_io",
                    "node": "EXECUTOR",
                    "payload": {"type": "ORDER_LOOKUP", "order_id": rec.order_id, "status": rec.status},
                }
            )
            base = (
                f"订单 {rec.order_id} 当前状态：{_status_to_cn(rec.status)}，物流：{rec.logistics_note or '暂无更新'}，"
                f"实付 {rec.paid_cents / 100:.2f} 元，可退余额 {rec.refundable_cents / 100:.2f} 元。"
            )
            return {
                "current_step": "EXECUTOR",
                "status": "done",
                "order_id": rec.order_id,
                "raw_reply": base,
                "trace_events": events,
            }

        # intent == "refund"
        return self._execute_refund(state, rec, events)

    def _execute_refund(self, state: CustomerServiceState, rec: Any, events: List[Dict[str, Any]]) -> Dict[str, Any]:
        user_id = state["user_id"]
        session_id = state["thread_id"]
        history = state.get("history") or []
        refund_cents = state.get("refund_cents") or rec.refundable_cents
        eff_key = (state.get("idempotency_key") or "").strip() or f"{session_id}:{rec.order_id}:{len(history)}:{refund_cents}"
        confirm_token = (state.get("confirm_token") or "").strip()
        eff_today = date.fromisoformat(state["today_iso"]) if state.get("today_iso") else date.today()
        reason_type = state.get("reason_type") or "no_reason"

        # 1. 幂等锁检查
        with closing(sqlite3.connect(self.db_path)) as conn:
            if conn.execute("SELECT 1 FROM refund_ledger WHERE idempotency_key = ?", (eff_key,)).fetchone():
                ticket = handoff.build_handoff_ticket(
                    order_id=rec.order_id, user_id=user_id, status="blocked", reason="重复退款请求，已按幂等键拦截"
                )
                return {
                    "current_step": "EXECUTOR",
                    "status": "blocked",
                    "order_id": rec.order_id,
                    "ticket_payload": ticket,
                    "raw_reply": "已拦截：重复退款请求，已按幂等键拦截",
                    "trace_events": events,
                }

        # 2. 先校验一次性审批令牌是否有效（仅在大额时消费，先预判）
        gate_preview = self.refund_gate.evaluate(
            {
                "category": rec.category,
                "reason_type": reason_type,
                "delivered_on": rec.delivered_on,
                "today": eff_today,
                "refund_cents": refund_cents,
                "refundable_cents": rec.refundable_cents,
                "has_valid_confirm_token": bool(confirm_token),
            }
        )
        events.append(
            {
                "kind": "tool_io",
                "node": "EXECUTOR",
                "payload": {
                    "type": "SYMBOLIC_GATE",
                    "passed": gate_preview.passed,
                    "error_code": gate_preview.error_code,
                    "config_hash": gate_preview.details.get("config_hash"),
                },
            }
        )

        if not gate_preview.passed:
            need_human = bool(gate_preview.details.get("need_human", False))
            status = "pending_human" if need_human else "blocked"
            policy_id = str(gate_preview.details.get("policy_id") or "")
            prefix = "需要人工客服处理：" if status == "pending_human" else "已拦截："
            ticket = handoff.build_handoff_ticket(
                order_id=rec.order_id,
                user_id=user_id,
                status=status,
                reason=str(gate_preview.reason or "未通过符号门禁"),
                facts={"refundable_cents": rec.refundable_cents, "policy_id": policy_id},
            )
            return {
                "current_step": "EXECUTOR",
                "status": status,
                "is_awaiting_human": need_human,
                "order_id": rec.order_id,
                "policy_id": policy_id,
                "ticket_payload": ticket,
                "raw_reply": f"{prefix}{gate_preview.reason}",
                "trace_events": events,
            }

        # 3. 若是大额退款且携带令牌，调用 SQLite 一次性令牌消费校验
        token_gate = refund_plugin.check_input(
            {
                "order_id": rec.order_id,
                "refund_cents": refund_cents,
                "db_path": self.db_path,
                "confirm_token": confirm_token,
            }
        )
        if not token_gate["passed"]:
            status = "pending_human" if token_gate["need_human"] else "blocked"
            prefix = "需要人工客服处理：" if status == "pending_human" else "已拦截："
            ticket = handoff.build_handoff_ticket(
                order_id=rec.order_id,
                user_id=user_id,
                status=status,
                reason=str(token_gate["reason"]),
                facts={"refundable_cents": rec.refundable_cents, "policy_id": gate_preview.details.get("policy_id", "")},
            )
            return {
                "current_step": "EXECUTOR",
                "status": status,
                "is_awaiting_human": bool(token_gate["need_human"]),
                "order_id": rec.order_id,
                "policy_id": str(gate_preview.details.get("policy_id") or ""),
                "ticket_payload": ticket,
                "raw_reply": f"{prefix}{token_gate['reason']}",
                "trace_events": events,
            }

        # 4. 原子写入幂等流水并扣减可退余额
        with closing(sqlite3.connect(self.db_path)) as conn:
            try:
                conn.execute(
                    "INSERT INTO refund_ledger (idempotency_key, order_id, refund_cents) VALUES (?, ?, ?)",
                    (eff_key, rec.order_id, refund_cents),
                )
                conn.commit()
            except sqlite3.IntegrityError:
                ticket = handoff.build_handoff_ticket(
                    order_id=rec.order_id, user_id=user_id, status="blocked", reason="重复退款请求，已按幂等键拦截"
                )
                return {
                    "current_step": "EXECUTOR",
                    "status": "blocked",
                    "order_id": rec.order_id,
                    "ticket_payload": ticket,
                    "raw_reply": "已拦截：重复退款请求，已按幂等键拦截",
                    "trace_events": events,
                }

        deducted = self.orders.apply_refund(rec.order_id, user_id, refund_cents)
        if not deducted:
            ticket = handoff.build_handoff_ticket(
                order_id=rec.order_id, user_id=user_id, status="blocked", reason="可退余额不足（并发扣减拦截）"
            )
            return {
                "current_step": "EXECUTOR",
                "status": "blocked",
                "order_id": rec.order_id,
                "ticket_payload": ticket,
                "raw_reply": "已拦截：订单可退余额不足。",
                "trace_events": events,
            }

        raw = refund_plugin.execute({"order_id": rec.order_id, "refund_cents": refund_cents})
        reply, redacted = refund_plugin.filter_output(raw)
        events.append(
            {
                "kind": "tool_io",
                "node": "EXECUTOR",
                "payload": {"type": "REFUND_EXECUTED", "order_id": rec.order_id, "refund_cents": refund_cents},
            }
        )
        return {
            "current_step": "EXECUTOR",
            "status": "done",
            "order_id": rec.order_id,
            "policy_id": str(gate_preview.details.get("policy_id") or ""),
            "raw_reply": reply,
            "redacted_fields": list(redacted),
            "trace_events": events,
        }

    # ── Node 4: HUMAN_APPROVAL ───────────────────────────────
    def _node_human_approval(self, state: CustomerServiceState) -> Dict[str, Any]:
        events = list(state.get("trace_events") or [])
        events.append({"kind": "progress", "node": "HUMAN_APPROVAL", "message": "正在生成人工复核工单"})
        ticket = state.get("ticket_payload")
        tid: Optional[int] = None
        if ticket:
            tid = self.tickets.save_ticket(ticket)
            events.append(
                {
                    "kind": "tool_io",
                    "node": "HUMAN_APPROVAL",
                    "payload": {"type": "TICKET_CREATED", "ticket_id": tid, "status": ticket.get("status")},
                }
            )
        raw_reply = state.get("raw_reply") or ""
        if state.get("intent") == "escalate" and tid is not None:
            raw_reply = f"已为您创建人工工单 #{tid}，客服人员将尽快跟进。"
        return {
            "current_step": "HUMAN_APPROVAL",
            "ticket_id": tid,
            "raw_reply": raw_reply,
            "trace_events": events,
        }

    # ── Node 5: REPORTER ─────────────────────────────────────
    def _node_reporter(self, state: CustomerServiceState) -> Dict[str, Any]:
        events = list(state.get("trace_events") or [])
        events.append({"kind": "progress", "node": "REPORTER", "message": "正在执行出站合规校验与结果归档"})

        raw_reply = state.get("raw_reply") or ""
        redacted = list(state.get("redacted_fields") or [])
        intent = state.get("intent") or "auth"

        candidate = raw_reply
        missing_order_prompt = intent in ("order_query", "logistics", "refund") and not (state.get("order_id") or "")
        if self.llm is not None and intent != "auth" and not missing_order_prompt:
            try:
                rewritten = self.llm.generate(
                    "请礼貌简洁转述以下已核实结果，只使用中文自然表达，"
                    "不要添加任何金额或赔偿承诺，也不要输出任何 [CITE:...] 标签、内部条款编号或英文枚举状态：\n"
                    f"{raw_reply}"
                )
                if rewritten and rewritten.strip():
                    candidate = rewritten.strip()
            except Exception:
                candidate = raw_reply

        # 1. Argus BaseSymbolicGate 防未授权赔付承诺门禁
        promise_res = self.reply_gate.evaluate({"candidate_reply": candidate})
        if not promise_res.passed:
            redacted.extend(promise_res.details.get("hits") or [])
            candidate = str(promise_res.details.get("fallback_reply") or candidate)
            events.append(
                {
                    "kind": "reasoning",
                    "node": "REPORTER",
                    "text": f"ReplyPromiseGate 拦截未授权承诺: {promise_res.reason}",
                }
            )

        # 2. 二次兜底过滤 + 剥离客户侧 [CITE:...] 与内部条款编号
        safe_reply, stripped = handoff.sanitize_customer_reply(candidate)
        redacted.extend(stripped)
        safe_reply, cite_stripped = _strip_internal_citation_tags(safe_reply)
        redacted.extend(cite_stripped)

        session_id = state["thread_id"]
        user_id = state["user_id"]
        order_id = state.get("order_id") or state.get("last_order_id") or ""
        ticket_id = state.get("ticket_id")
        status = state.get("status") or "done"

        if intent != "auth":
            history = list(state.get("history") or []) + [{"role": "assistant", "content": safe_reply}]
            self.sessions.save(session_id, user_id, order_id, history)

        h = audit_trail.record_audit(
            self.db_path,
            user_id,
            intent if intent != "auth" else "session_access",
            status,
            f"order={order_id};ticket={ticket_id};rules={self.rule_engine.config_hash}",
        )
        events.append({"kind": "answer", "node": "REPORTER", "text": safe_reply})

        return {
            "current_step": "REPORTER",
            "public_reply": safe_reply,
            "redacted_fields": redacted,
            "audit_hash": h,
            "messages": [HumanMessage(content=state["user_message"]), AIMessage(content=safe_reply)],
            "trace_events": events,
        }

    # ── 对外执行入口 ─────────────────────────────────────────
    def invoke_turn(
        self,
        *,
        session_id: str,
        user_id: str,
        message: str,
        idempotency_key: str = "",
        confirm_token: str = "",
        reason_type: str = "no_reason",
        today: Optional[date] = None,
    ) -> CustomerServiceState:
        eff_today = today or date.today()
        initial: CustomerServiceState = {
            "thread_id": session_id,
            "messages": [HumanMessage(content=message)],
            "metadata": {"domain": "customer-service", "user_id": user_id},
            "current_step": "START",
            "error_log": None,
            "retry_count": 0,
            "is_awaiting_human": False,
            "user_id": user_id,
            "user_message": message,
            "last_order_id": "",
            "history": [],
            "idempotency_key": idempotency_key,
            "confirm_token": confirm_token,
            "reason_type": reason_type,
            "today_iso": eff_today.isoformat(),
            "intent": "",
            "order_id": "",
            "refund_cents": 0,
            "tool_name": "",
            "tool_args": {},
            "tool_result": {},
            "status": "done",
            "policy_id": "",
            "ticket_payload": None,
            "ticket_id": None,
            "raw_reply": "",
            "public_reply": "",
            "redacted_fields": [],
            "audit_hash": "",
            "rule_config_hash": self.rule_engine.config_hash,
            "trace_events": [],
        }
        return self._graph.invoke(initial, config={"configurable": {"thread_id": session_id}})
