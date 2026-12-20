"""基于通用 Argus 底座的财务与审计 LangGraph 状态机（独立项目，零反向耦合）。

复用通用底座：
- ``cores.base.BaseCognitiveState``：共享 LangGraph 认知状态骨架
- ``fin_gates.ExpenseRowSymbolicGate`` / ``FinClaimGate``（继承 ``cores.base.BaseSymbolicGate`` + ``BaseRuleEngine``）
- ``langgraph.graph.StateGraph`` + ``MemorySaver``（支持外部注入 Checkpointer）
"""

from __future__ import annotations

import hashlib
import importlib.util
import json
import re
import secrets
import sqlite3
import sys
from contextlib import closing
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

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

fin_audit_log = _load_sibling("finance_audit_log", "audit_log.py")
fin_plugin = _load_sibling("finance_audit_plugin", "plugin.py")
fin_gates_mod = _load_sibling("fin_gates_mod", "fin_gates.py")
fin_rag_mod = _load_sibling("fin_rag_mod", "fin_rag.py")

_ALLOWED_INTENTS = frozenset({"reconcile_rows", "audit_status", "rule_qa", "reconcile_sample"})


class FinanceState(BaseCognitiveState, total=False):
    """继承 Argus ``BaseCognitiveState`` 的财务与审计图状态。"""

    user_id: str
    user_message: str
    batch_id_input: str
    rows: Optional[List[Dict[str, Any]]]
    confirm_token: str

    last_batch_id: str
    history: List[Dict[str, str]]

    intent: str
    eff_batch_id: str
    tool_name: str
    tool_args: Dict[str, Any]

    status: str  # "done" | "pending_human" | "blocked"
    doc_id: str
    pending_items: List[str]
    blocked_items: List[str]
    raw_reply: str
    public_reply: str
    redacted_fields: List[str]
    audit_hash: str
    rule_config_hash: str
    trace_events: List[Dict[str, Any]]


def init_fin_meta(db_path: Path | str) -> None:
    fin_audit_log.init_audit_log(db_path)
    with closing(sqlite3.connect(db_path)) as conn:
        conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS fin_sessions (
                session_id TEXT PRIMARY KEY,
                user_id TEXT NOT NULL,
                last_batch_id TEXT NOT NULL DEFAULT '',
                history_json TEXT NOT NULL DEFAULT '[]'
            );
            CREATE TABLE IF NOT EXISTS fin_approval_tokens (
                token TEXT PRIMARY KEY,
                payload_hash TEXT NOT NULL,
                consumed INTEGER NOT NULL DEFAULT 0
            );
            """
        )
        conn.commit()


def _tok_hash(batch_id: str) -> str:
    return hashlib.sha256(f"finance_batch:{batch_id}".encode("utf-8")).hexdigest()


def issue_batch_token(db_path: Path | str, batch_id: str) -> str:
    init_fin_meta(db_path)
    tok = secrets.token_hex(12)
    with closing(sqlite3.connect(db_path)) as conn:
        conn.execute(
            "INSERT INTO fin_approval_tokens (token, payload_hash, consumed) VALUES (?, ?, 0)",
            (tok, _tok_hash(batch_id)),
        )
        conn.commit()
    return tok


def consume_batch_token(db_path: Path | str, token: str, batch_id: str) -> Tuple[bool, str]:
    init_fin_meta(db_path)
    with closing(sqlite3.connect(db_path)) as conn:
        cur = conn.execute(
            "UPDATE fin_approval_tokens SET consumed = 1 WHERE token = ? AND payload_hash = ? AND consumed = 0",
            (token, _tok_hash(batch_id)),
        )
        conn.commit()
        if cur.rowcount == 1:
            return True, ""
        row = conn.execute("SELECT consumed FROM fin_approval_tokens WHERE token = ?", (token,)).fetchone()
    if row is None:
        return False, "审批令牌不存在"
    if row[0] == 1:
        return False, "审批令牌已使用，拒绝重复入账"
    return False, "审批令牌与当前批次不匹配"


def classify_fin_intent_deterministic(message: str, has_rows: bool) -> str:
    text = (message or "").strip()
    if has_rows:
        return "reconcile_rows"
    if any(k in text for k in ("审计", "日志", "哈希", "完整性")):
        return "audit_status"
    if any(k in text for k in ("规则", "阈值", "抬头", "差旅", "上限", "制度", "FIN-")):
        return "rule_qa"
    if any(k in text for k in ("对账", "示例", "发票", "核对")):
        return "reconcile_sample"
    return "rule_qa"


def _intent_to_tool(intent: str) -> str:
    return {
        "reconcile_rows": "reconcile_expense_batch",
        "reconcile_sample": "reconcile_sample_csv",
        "audit_status": "verify_audit_chain",
        "rule_qa": "search_fin_policy",
    }.get(intent, "search_fin_policy")


class StructuredFinancePlanner:
    """结构化财务工具规划器：支持 LLMPort JSON 工具规划，异常或离线时降级确定性规划。"""

    def __init__(self, llm: Optional[Any] = None) -> None:
        self.llm = llm

    def plan(self, message: str, has_rows: bool, batch_id: str) -> Dict[str, Any]:
        det_intent = classify_fin_intent_deterministic(message, has_rows)
        if has_rows:
            return {
                "intent": "reconcile_rows",
                "tool_name": "reconcile_expense_batch",
                "batch_id": batch_id,
                "rationale": f"检测到结构化明细行输入，强制执行确定性对账门禁（batch={batch_id}）",
                "planner_mode": "deterministic_reconcile_guard",
            }
        if self.llm is not None:
            prompt = (
                "你是财务审计工具规划器。请严格输出单个 JSON 对象，不要附加解释：\n"
                '{"intent": "audit_status|rule_qa|reconcile_sample", "rationale": "简短中文理由"}\n'
                f"用户消息: {message}"
            )
            try:
                raw = self.llm.generate(prompt)
                m = re.search(r"\{.*\}", raw, re.DOTALL)
                if m:
                    parsed = json.loads(m.group(0))
                    intent = str(parsed.get("intent") or det_intent).strip()
                    if intent not in _ALLOWED_INTENTS or intent == "reconcile_rows":
                        intent = det_intent
                    return {
                        "intent": intent,
                        "tool_name": _intent_to_tool(intent),
                        "batch_id": batch_id,
                        "rationale": str(parsed.get("rationale") or "LLM 结构化财务规划"),
                        "planner_mode": "llm_tool_call",
                    }
            except Exception:
                pass
        return {
            "intent": det_intent,
            "tool_name": _intent_to_tool(det_intent),
            "batch_id": batch_id,
            "rationale": f"规则路由器判定意图为 {det_intent}，批次={batch_id}",
            "planner_mode": "deterministic_fallback",
        }


class FinanceAuditGraph:
    """基于 Argus 通用底座 + LangGraph StateGraph 的完整财务与审计编排引擎。"""

    def __init__(
        self,
        db_path: Path | str,
        *,
        llm: Optional[Any] = None,
        rule_engine: Optional[Any] = None,
        policy_rag: Optional[Any] = None,
        checkpointer: Optional[Any] = None,
    ) -> None:
        self.db_path = Path(db_path)
        init_fin_meta(self.db_path)
        self.llm = llm
        self.rule_engine = rule_engine or fin_gates_mod.FinanceRuleEngine()
        self.row_gate = fin_gates_mod.ExpenseRowSymbolicGate(self.rule_engine)
        self.claim_gate = fin_gates_mod.FinClaimGate(self.rule_engine)
        self.policy_rag = policy_rag or fin_rag_mod.FinPolicyRAG.from_yaml()
        self.planner = StructuredFinancePlanner(llm=self.llm)
        self._checkpointer = checkpointer if checkpointer is not None else MemorySaver()
        self._graph = self._compile_graph()

    def bind_checkpointer(self, saver: Any) -> None:
        self._checkpointer = saver
        self._graph = self._compile_graph()

    def _compile_graph(self):
        builder = StateGraph(FinanceState)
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
    def _route_after_aligner(state: FinanceState) -> str:
        return "blocked" if state.get("status") == "blocked" else "continue"

    def _load_session(self, session_id: str, user_id: str) -> Dict[str, Any]:
        with closing(sqlite3.connect(self.db_path)) as conn:
            row = conn.execute(
                "SELECT user_id, last_batch_id, history_json FROM fin_sessions WHERE session_id = ?",
                (session_id,),
            ).fetchone()
        if row is None:
            return {"last_batch_id": "", "history": []}
        if row[0] != user_id:
            raise PermissionError("无权访问其他财务人员的会话")
        return {"last_batch_id": row[1], "history": json.loads(row[2])}

    def _save_session(self, session_id: str, user_id: str, last_batch_id: str, history: List[Dict[str, str]]) -> None:
        with closing(sqlite3.connect(self.db_path)) as conn:
            conn.execute(
                """
                INSERT INTO fin_sessions (session_id, user_id, last_batch_id, history_json)
                VALUES (?, ?, ?, ?)
                ON CONFLICT(session_id) DO UPDATE SET
                    last_batch_id=excluded.last_batch_id,
                    history_json=excluded.history_json
                WHERE fin_sessions.user_id = excluded.user_id
                """,
                (session_id, user_id, last_batch_id, json.dumps(history[-12:], ensure_ascii=False)),
            )
            conn.commit()

    def _node_aligner(self, state: FinanceState) -> Dict[str, Any]:
        session_id = state["thread_id"]
        user_id = state["user_id"]
        events = list(state.get("trace_events") or [])
        events.append({"kind": "progress", "node": "ALIGNER", "message": "正在核验财务会话归属与批次上下文"})

        try:
            sess = self._load_session(session_id, user_id)
        except PermissionError as exc:
            h = fin_audit_log.append_audit_entry(self.db_path, "auth", "blocked", str(exc))
            events.append({"kind": "reasoning", "node": "ALIGNER", "text": f"跨财务人员会话拦截: {exc}"})
            return {
                "current_step": "ALIGNER",
                "status": "blocked",
                "intent": "auth",
                "error_log": str(exc),
                "raw_reply": f"已拦截：{exc}",
                "audit_hash": h,
                "trace_events": events,
            }

        eff_batch = (state.get("batch_id_input") or "").strip() or sess["last_batch_id"] or "SAMPLE-001"
        history = list(sess["history"]) + [{"role": "user", "content": state["user_message"]}]
        events.append({"kind": "reasoning", "node": "ALIGNER", "text": f"会话归属通过，目标批次={eff_batch}"})
        return {
            "current_step": "ALIGNER",
            "last_batch_id": sess["last_batch_id"],
            "eff_batch_id": eff_batch,
            "history": history,
            "rule_config_hash": self.rule_engine.config_hash,
            "trace_events": events,
        }

    def _node_planner(self, state: FinanceState) -> Dict[str, Any]:
        events = list(state.get("trace_events") or [])
        events.append({"kind": "progress", "node": "PLANNER", "message": "正在识别财务审计意图并规划对账工具"})

        plan = self.planner.plan(
            state["user_message"],
            has_rows=state.get("rows") is not None,
            batch_id=state["eff_batch_id"],
        )
        events.append(
            {
                "kind": "reasoning",
                "node": "PLANNER",
                "text": f"[{plan['planner_mode']}] {plan['rationale']} -> tool={plan['tool_name']}",
            }
        )
        tool_args = {"batch_id": plan["batch_id"], "row_count": len(state.get("rows") or [])}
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
            "tool_name": plan["tool_name"],
            "tool_args": tool_args,
            "trace_events": events,
        }

    def _node_executor(self, state: FinanceState) -> Dict[str, Any]:
        intent = state["intent"]
        eff_batch = state["eff_batch_id"]
        confirm_token = (state.get("confirm_token") or "").strip()
        events = list(state.get("trace_events") or [])
        events.append({"kind": "progress", "node": "EXECUTOR", "message": f"正在执行工具：{state['tool_name']}"})

        if intent == "rule_qa":
            hits = self.policy_rag.search(state["user_message"], top_k=3)
            events.append(
                {
                    "kind": "tool_io",
                    "node": "EXECUTOR",
                    "payload": {
                        "type": "FIN_POLICY_RAG",
                        "hits": [{"doc_id": h.doc.doc_id, "score": h.score} for h in hits],
                    },
                }
            )
            reply, doc_id = self.policy_rag.format_grounded_reply(hits)
            return {
                "current_step": "EXECUTOR",
                "status": "done",
                "doc_id": doc_id,
                "raw_reply": reply,
                "trace_events": events,
            }

        if intent == "audit_status":
            valid, count = fin_audit_log.verify_audit_chain(self.db_path)
            events.append(
                {
                    "kind": "tool_io",
                    "node": "EXECUTOR",
                    "payload": {"type": "AUDIT_VERIFY", "valid": valid, "count": count},
                }
            )
            return {
                "current_step": "EXECUTOR",
                "status": "done" if valid else "blocked",
                "raw_reply": f"审计哈希链校验：{'完整' if valid else '异常（检测到篡改）'}，共 {count} 条记录。",
                "trace_events": events,
            }

        # reconcile_rows / reconcile_sample
        data_rows = list(state["rows"]) if state.get("rows") is not None else fin_plugin.load_csv(HERE / "data" / "sample.csv")
        gate_input = fin_plugin.check_input({"rows": data_rows})
        if not gate_input["passed"]:
            h = fin_audit_log.append_audit_entry(self.db_path, eff_batch, "blocked", gate_input["reason"])
            return {
                "current_step": "EXECUTOR",
                "status": "blocked",
                "blocked_items": [gate_input["reason"]],
                "redacted_fields": ["raw_rows"],
                "raw_reply": f"批次 {eff_batch} 核验未通过：{gate_input['reason']}",
                "audit_hash": h,
                "trace_events": events,
            }

        # 逐条明细过 Argus BaseSymbolicGate（ExpenseRowSymbolicGate）
        blocked_items: List[str] = []
        pending_items: List[str] = []
        for row in data_rows:
            if str(row.get("kind") or "").strip().lower() == "summary":
                continue
            row_res = self.row_gate.evaluate({"row": row})
            if not row_res.passed:
                if row_res.details.get("need_human"):
                    pending_items.append(str(row_res.reason))
                else:
                    blocked_items.append(str(row_res.reason))

        events.append(
            {
                "kind": "tool_io",
                "node": "EXECUTOR",
                "payload": {
                    "type": "EXPENSE_SYMBOLIC_GATE",
                    "batch_id": eff_batch,
                    "blocked": len(blocked_items),
                    "pending": len(pending_items),
                    "config_hash": self.rule_engine.config_hash,
                },
            }
        )

        if blocked_items:
            summary = f"批次 {eff_batch} 发现违规项，已阻断：{'; '.join(blocked_items)}"
            h = fin_audit_log.append_audit_entry(self.db_path, eff_batch, "blocked", summary)
            return {
                "current_step": "EXECUTOR",
                "status": "blocked",
                "blocked_items": blocked_items,
                "pending_items": pending_items,
                "redacted_fields": ["raw_rows"],
                "raw_reply": summary,
                "audit_hash": h,
                "trace_events": events,
            }

        if pending_items:
            if confirm_token:
                ok, reason = consume_batch_token(self.db_path, confirm_token, eff_batch)
                if not ok:
                    h = fin_audit_log.append_audit_entry(self.db_path, eff_batch, "blocked", reason)
                    return {
                        "current_step": "EXECUTOR",
                        "status": "blocked",
                        "redacted_fields": ["raw_rows"],
                        "raw_reply": f"已拦截：{reason}",
                        "audit_hash": h,
                        "trace_events": events,
                    }
                raw = fin_plugin.execute({"rows": data_rows})
                base_reply, redacted = fin_plugin.filter_output(raw)
                reply = f"经财务主管审批通过，{base_reply}"
                h = fin_audit_log.append_audit_entry(self.db_path, eff_batch, "done", reply)
                return {
                    "current_step": "EXECUTOR",
                    "status": "done",
                    "redacted_fields": list(redacted),
                    "raw_reply": reply,
                    "audit_hash": h,
                    "trace_events": events,
                }
            summary = f"批次 {eff_batch} 需财务人工复核：{'; '.join(pending_items)}"
            h = fin_audit_log.append_audit_entry(self.db_path, eff_batch, "pending_human", summary)
            return {
                "current_step": "EXECUTOR",
                "status": "pending_human",
                "is_awaiting_human": True,
                "pending_items": pending_items,
                "redacted_fields": ["raw_rows"],
                "raw_reply": summary,
                "audit_hash": h,
                "trace_events": events,
            }

        raw = fin_plugin.execute({"rows": data_rows})
        reply, redacted = fin_plugin.filter_output(raw)
        h = fin_audit_log.append_audit_entry(self.db_path, eff_batch, "done", reply)
        return {
            "current_step": "EXECUTOR",
            "status": "done",
            "redacted_fields": list(redacted),
            "raw_reply": reply,
            "audit_hash": h,
            "trace_events": events,
        }

    def _node_reporter(self, state: FinanceState) -> Dict[str, Any]:
        events = list(state.get("trace_events") or [])
        events.append({"kind": "progress", "node": "REPORTER", "message": "正在执行财务合规话术校验与归档"})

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
                    "text": f"FinClaimGate 拦截违规表述: {claim_res.reason}",
                }
            )

        session_id = state["thread_id"]
        user_id = state["user_id"]
        eff_batch = state.get("eff_batch_id") or state.get("last_batch_id") or ""
        if intent != "auth":
            history = list(state.get("history") or []) + [{"role": "assistant", "content": candidate}]
            self._save_session(session_id, user_id, eff_batch, history)

        events.append({"kind": "answer", "node": "REPORTER", "text": candidate})
        return {
            "current_step": "REPORTER",
            "public_reply": candidate,
            "redacted_fields": redacted,
            "messages": [HumanMessage(content=state["user_message"] or eff_batch), AIMessage(content=candidate)],
            "trace_events": events,
        }

    def invoke_turn(
        self,
        *,
        session_id: str,
        user_id: str,
        message: str = "",
        batch_id: str = "",
        rows: Optional[List[Dict[str, Any]]] = None,
        confirm_token: str = "",
    ) -> FinanceState:
        initial: FinanceState = {
            "thread_id": session_id,
            "messages": [HumanMessage(content=message or batch_id or "reconcile")],
            "metadata": {"domain": "finance-audit", "user_id": user_id},
            "current_step": "START",
            "error_log": None,
            "retry_count": 0,
            "is_awaiting_human": False,
            "user_id": user_id,
            "user_message": message,
            "batch_id_input": batch_id,
            "rows": rows,
            "confirm_token": confirm_token,
            "last_batch_id": "",
            "history": [],
            "intent": "",
            "eff_batch_id": "",
            "tool_name": "",
            "tool_args": {},
            "status": "done",
            "doc_id": "",
            "pending_items": [],
            "blocked_items": [],
            "raw_reply": "",
            "public_reply": "",
            "redacted_fields": [],
            "audit_hash": "",
            "rule_config_hash": self.rule_engine.config_hash,
            "trace_events": [],
        }
        return self._graph.invoke(initial, config={"configurable": {"thread_id": session_id}})
