"""基于通用 Argus 底座的采购与供应链 LangGraph 状态机（独立项目，零反向耦合）。"""

from __future__ import annotations

import hashlib
import importlib.util
import json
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

proc_gates_mod = _load_sibling("proc_gates_mod", "proc_gates.py")
proc_rag_mod = _load_sibling("proc_rag_mod", "proc_rag.py")

GENESIS_HASH = "0" * 64


class ProcurementState(BaseCognitiveState, total=False):
    user_id: str
    user_message: str
    mode: str  # "purchase_order" | "policy_qa"
    vendor_id: str
    vendor_name: str
    vendor_approved: bool
    vendor_blacklisted: bool
    qty: int
    unit_price_cents: int
    tax_rate: float
    freight_cents: int
    gr_qty: Optional[int]
    invoice_qty: Optional[int]
    invoice_total_cents: Optional[int]
    competitor_quotes: Optional[Dict[str, int]]
    confirm_token: str

    history: List[Dict[str, str]]
    status: str
    po_id: Optional[int]
    doc_id: str
    total_cents: int
    raw_reply: str
    public_reply: str
    redacted_fields: List[str]
    audit_hash: str
    rule_config_hash: str
    trace_events: List[Dict[str, Any]]


def init_proc_db(db_path: Path | str) -> None:
    with closing(sqlite3.connect(db_path)) as conn:
        conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS proc_orders (
                po_id INTEGER PRIMARY KEY AUTOINCREMENT,
                vendor_id TEXT NOT NULL,
                user_id TEXT NOT NULL,
                total_cents INTEGER NOT NULL,
                status TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS proc_sessions (
                session_id TEXT PRIMARY KEY,
                user_id TEXT NOT NULL,
                history_json TEXT NOT NULL DEFAULT '[]'
            );
            CREATE TABLE IF NOT EXISTS proc_approval_tokens (
                token TEXT PRIMARY KEY,
                payload_hash TEXT NOT NULL,
                consumed INTEGER NOT NULL DEFAULT 0
            );
            CREATE TABLE IF NOT EXISTS proc_audit_log (
                seq INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id TEXT NOT NULL,
                action TEXT NOT NULL,
                status TEXT NOT NULL,
                detail TEXT NOT NULL,
                prev_hash TEXT NOT NULL,
                entry_hash TEXT NOT NULL
            );
            """
        )
        conn.commit()


def _tok_hash(vendor_id: str, qty: int, unit_price_cents: int) -> str:
    return hashlib.sha256(f"{vendor_id}:{qty}:{unit_price_cents}".encode("utf-8")).hexdigest()


def _audit_hash(prev: str, user_id: str, action: str, status: str, detail: str) -> str:
    return hashlib.sha256(f"{prev}|{user_id}|{action}|{status}|{detail}".encode("utf-8")).hexdigest()


def verify_proc_audit(db_path: Path | str) -> Tuple[bool, int]:
    init_proc_db(db_path)
    with closing(sqlite3.connect(db_path)) as conn:
        rows = conn.execute(
            "SELECT user_id, action, status, detail, prev_hash, entry_hash FROM proc_audit_log ORDER BY seq ASC"
        ).fetchall()
    expected = GENESIS_HASH
    for user_id, action, status, detail, prev, entry in rows:
        if prev != expected or _audit_hash(prev, user_id, action, status, detail) != entry:
            return False, len(rows)
        expected = entry
    return True, len(rows)


class ProcurementGraph:
    """基于 Argus 通用底座 + LangGraph StateGraph 的采购与供应链编排引擎。"""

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
        init_proc_db(self.db_path)
        self.llm = llm
        self.rule_engine = rule_engine or proc_gates_mod.ProcurementRuleEngine()
        self.po_gate = proc_gates_mod.PurchaseOrderSymbolicGate(self.rule_engine)
        self.leak_gate = proc_gates_mod.CompetitorLeakGate(self.rule_engine)
        self.policy_rag = policy_rag or proc_rag_mod.ProcPolicyRAG.from_yaml()
        self._checkpointer = checkpointer if checkpointer is not None else MemorySaver()
        self._graph = self._compile_graph()

    def bind_checkpointer(self, saver: Any) -> None:
        self._checkpointer = saver
        self._graph = self._compile_graph()

    def issue_token(self, vendor_id: str, qty: int, unit_price_cents: int) -> str:
        tok = secrets.token_hex(12)
        with closing(sqlite3.connect(self.db_path)) as conn:
            conn.execute(
                "INSERT INTO proc_approval_tokens (token, payload_hash, consumed) VALUES (?, ?, 0)",
                (tok, _tok_hash(vendor_id, qty, unit_price_cents)),
            )
            conn.commit()
        return tok

    def _consume_token(self, token: str, vendor_id: str, qty: int, unit_price_cents: int) -> Tuple[bool, str]:
        with closing(sqlite3.connect(self.db_path)) as conn:
            cur = conn.execute(
                "UPDATE proc_approval_tokens SET consumed = 1 WHERE token = ? AND payload_hash = ? AND consumed = 0",
                (token, _tok_hash(vendor_id, qty, unit_price_cents)),
            )
            conn.commit()
            if cur.rowcount == 1:
                return True, ""
            row = conn.execute("SELECT consumed FROM proc_approval_tokens WHERE token = ?", (token,)).fetchone()
        if row is None:
            return False, "审批令牌不存在"
        if row[0] == 1:
            return False, "审批令牌已使用，拒绝重复下单"
        return False, "审批令牌与当前采购参数不匹配"

    def _record_audit(self, user_id: str, action: str, status: str, detail: str) -> str:
        with closing(sqlite3.connect(self.db_path)) as conn:
            last = conn.execute("SELECT entry_hash FROM proc_audit_log ORDER BY seq DESC LIMIT 1").fetchone()
            prev = last[0] if last else GENESIS_HASH
            entry = _audit_hash(prev, user_id, action, status, detail)
            conn.execute(
                "INSERT INTO proc_audit_log (user_id, action, status, detail, prev_hash, entry_hash) "
                "VALUES (?, ?, ?, ?, ?, ?)",
                (user_id, action, status, detail, prev, entry),
            )
            conn.commit()
        return entry

    def _load_session(self, session_id: str, user_id: str) -> List[Dict[str, str]]:
        with closing(sqlite3.connect(self.db_path)) as conn:
            row = conn.execute(
                "SELECT user_id, history_json FROM proc_sessions WHERE session_id = ?", (session_id,)
            ).fetchone()
        if row is None:
            return []
        if row[0] != user_id:
            raise PermissionError("无权访问其他采购员的会话")
        return json.loads(row[1])

    def _save_session(self, session_id: str, user_id: str, history: List[Dict[str, str]]) -> None:
        with closing(sqlite3.connect(self.db_path)) as conn:
            conn.execute(
                """
                INSERT INTO proc_sessions (session_id, user_id, history_json)
                VALUES (?, ?, ?)
                ON CONFLICT(session_id) DO UPDATE SET history_json=excluded.history_json
                WHERE proc_sessions.user_id = excluded.user_id
                """,
                (session_id, user_id, json.dumps(history[-12:], ensure_ascii=False)),
            )
            conn.commit()

    def _compile_graph(self):
        builder = StateGraph(ProcurementState)
        builder.add_node("ALIGNER", self._node_aligner)
        builder.add_node("EXECUTOR", self._node_executor)
        builder.add_node("REPORTER", self._node_reporter)
        builder.add_edge(START, "ALIGNER")
        builder.add_conditional_edges(
            "ALIGNER",
            lambda s: "blocked" if s.get("status") == "blocked" else "continue",
            {"blocked": "REPORTER", "continue": "EXECUTOR"},
        )
        builder.add_edge("EXECUTOR", "REPORTER")
        builder.add_edge("REPORTER", END)
        return builder.compile(checkpointer=self._checkpointer)

    def _node_aligner(self, state: ProcurementState) -> Dict[str, Any]:
        events = list(state.get("trace_events") or [])
        events.append({"kind": "progress", "node": "ALIGNER", "message": "正在核验采购员会话归属"})
        try:
            history = self._load_session(state["thread_id"], state["user_id"])
        except PermissionError as exc:
            events.append({"kind": "reasoning", "node": "ALIGNER", "text": f"跨采购员会话拦截: {exc}"})
            return {
                "current_step": "ALIGNER",
                "status": "blocked",
                "mode": "auth",
                "raw_reply": f"已拦截：{exc}",
                "trace_events": events,
            }
        events.append({"kind": "reasoning", "node": "ALIGNER", "text": f"会话归属通过，模式={state['mode']}"})
        return {
            "current_step": "ALIGNER",
            "history": history,
            "rule_config_hash": self.rule_engine.config_hash,
            "trace_events": events,
        }

    def _node_executor(self, state: ProcurementState) -> Dict[str, Any]:
        events = list(state.get("trace_events") or [])
        if state["mode"] == "policy_qa":
            events.append({"kind": "progress", "node": "EXECUTOR", "message": "正在检索采购与供应链制度"})
            hits = self.policy_rag.search(state.get("user_message") or "", top_k=3)
            events.append(
                {
                    "kind": "tool_io",
                    "node": "EXECUTOR",
                    "payload": {
                        "type": "PROC_POLICY_RAG",
                        "hits": [{"doc_id": h.doc.doc_id, "score": h.score} for h in hits],
                    },
                }
            )
            reply, doc_id = self.policy_rag.format_grounded_reply(hits)
            return {
                "current_step": "EXECUTOR",
                "status": "done" if hits else "pending_human",
                "doc_id": doc_id,
                "raw_reply": reply,
                "trace_events": events,
            }

        events.append({"kind": "progress", "node": "EXECUTOR", "message": "正在执行采购单准入、三单匹配与大额审批门禁"})
        gate_ctx = {
            "vendor_name": state["vendor_name"],
            "vendor_approved": state.get("vendor_approved", True),
            "vendor_blacklisted": state.get("vendor_blacklisted", False),
            "qty": state["qty"],
            "unit_price_cents": state["unit_price_cents"],
            "tax_rate": state.get("tax_rate", 0.0),
            "freight_cents": state.get("freight_cents", 0),
            "gr_qty": state.get("gr_qty"),
            "invoice_qty": state.get("invoice_qty"),
            "invoice_total_cents": state.get("invoice_total_cents"),
            "approved_by_director": False,
        }
        gate = self.po_gate.evaluate(gate_ctx)
        events.append(
            {
                "kind": "tool_io",
                "node": "EXECUTOR",
                "payload": {
                    "type": "PO_SYMBOLIC_GATE",
                    "passed": gate.passed,
                    "error_code": gate.error_code,
                    "total_cents": gate.details.get("total_cents", 0),
                    "config_hash": gate.details.get("config_hash"),
                },
            }
        )

        if not gate.passed:
            need_human = bool(gate.details.get("need_human", False))
            confirm_token = (state.get("confirm_token") or "").strip()
            if need_human and confirm_token:
                ok, reason = self._consume_token(
                    confirm_token, state["vendor_id"], state["qty"], state["unit_price_cents"]
                )
                if not ok:
                    return {
                        "current_step": "EXECUTOR",
                        "status": "blocked",
                        "total_cents": int(gate.details.get("total_cents") or 0),
                        "redacted_fields": ["competitor_quotes"],
                        "raw_reply": f"已拦截：{reason}",
                        "trace_events": events,
                    }
                gate_ctx["approved_by_director"] = True
                gate = self.po_gate.evaluate(gate_ctx)
            else:
                return {
                    "current_step": "EXECUTOR",
                    "status": "pending_human" if need_human else "blocked",
                    "is_awaiting_human": need_human,
                    "total_cents": int(gate.details.get("total_cents") or 0),
                    "redacted_fields": ["competitor_quotes"],
                    "raw_reply": str(gate.reason or "采购单未通过门禁"),
                    "trace_events": events,
                }

        total_cents = int(gate.details.get("total_cents") or 0)
        with closing(sqlite3.connect(self.db_path)) as conn:
            cur = conn.execute(
                "INSERT INTO proc_orders (vendor_id, user_id, total_cents, status) VALUES (?, ?, ?, ?)",
                (state["vendor_id"], state["user_id"], total_cents, "approved"),
            )
            conn.commit()
            po_id = int(cur.lastrowid)

        return {
            "current_step": "EXECUTOR",
            "status": "done",
            "po_id": po_id,
            "total_cents": total_cents,
            "redacted_fields": ["competitor_quotes", "internal_target_price"],
            "raw_reply": f"已为供应商 {state['vendor_name']} 生成采购单，含税含运费总额 {total_cents / 100:.2f} 元。",
            "trace_events": events,
        }

    def _node_reporter(self, state: ProcurementState) -> Dict[str, Any]:
        events = list(state.get("trace_events") or [])
        events.append({"kind": "progress", "node": "REPORTER", "message": "正在执行竞品报价保密检查与审计归档"})

        raw_reply = state.get("raw_reply") or ""
        status = state.get("status") or "done"
        mode = state.get("mode") or "purchase_order"
        redacted = list(state.get("redacted_fields") or [])

        candidate = raw_reply
        if self.llm is not None and status == "done" and mode != "auth":
            try:
                candidate = self.llm.generate(raw_reply)
            except Exception:
                candidate = raw_reply

        leak_res = self.leak_gate.evaluate(
            {"candidate_reply": candidate, "competitor_quotes": state.get("competitor_quotes")}
        )
        if not leak_res.passed:
            redacted.append("competitor_quote_scrubbed")
            candidate = str(leak_res.details.get("fallback_reply") or candidate)
            events.append(
                {
                    "kind": "reasoning",
                    "node": "REPORTER",
                    "text": f"CompetitorLeakGate 拦截竞品报价泄露: {leak_res.reason}",
                }
            )

        if mode != "auth":
            history = list(state.get("history") or []) + [{"role": "assistant", "content": candidate}]
            self._save_session(state["thread_id"], state["user_id"], history)

        h = self._record_audit(
            state["user_id"],
            mode if mode != "auth" else "session_access",
            status,
            f"vendor={state.get('vendor_id', '')};po={state.get('po_id')};rules={self.rule_engine.config_hash}",
        )
        events.append({"kind": "answer", "node": "REPORTER", "text": candidate})

        return {
            "current_step": "REPORTER",
            "public_reply": candidate,
            "redacted_fields": redacted,
            "audit_hash": h,
            "messages": [HumanMessage(content=state.get("user_message") or "po"), AIMessage(content=candidate)],
            "trace_events": events,
        }

    def invoke_turn(self, initial: ProcurementState) -> ProcurementState:
        return self._graph.invoke(initial, config={"configurable": {"thread_id": initial["thread_id"]}})
