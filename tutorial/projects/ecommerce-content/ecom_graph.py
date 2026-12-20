"""基于通用 Argus 底座的电商与内容运营 LangGraph 状态机（独立项目，零反向耦合）。"""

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

ecom_gates_mod = _load_sibling("ecom_gates_mod", "ecom_gates.py")
ecom_rag_mod = _load_sibling("ecom_rag_mod", "ecom_rag.py")

GENESIS_HASH = "0" * 64


class EcomState(BaseCognitiveState, total=False):
    user_id: str
    user_message: str
    mode: str  # "publish_copy" | "policy_qa"
    sku: str
    copy_input: str
    candidate_copy: str
    pim_price_yuan: float
    cost_yuan: float
    batch_publish: bool
    confirm_token: str

    history: List[Dict[str, str]]
    status: str
    pub_id: Optional[int]
    doc_id: str
    raw_reply: str
    public_reply: str
    redacted_fields: List[str]
    audit_hash: str
    rule_config_hash: str
    trace_events: List[Dict[str, Any]]


def init_ecom_db(db_path: Path | str) -> None:
    with closing(sqlite3.connect(db_path)) as conn:
        conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS ecom_publications (
                pub_id INTEGER PRIMARY KEY AUTOINCREMENT,
                sku TEXT NOT NULL,
                user_id TEXT NOT NULL,
                copy TEXT NOT NULL,
                status TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS ecom_sessions (
                session_id TEXT PRIMARY KEY,
                user_id TEXT NOT NULL,
                history_json TEXT NOT NULL DEFAULT '[]'
            );
            CREATE TABLE IF NOT EXISTS ecom_approval_tokens (
                token TEXT PRIMARY KEY,
                payload_hash TEXT NOT NULL,
                consumed INTEGER NOT NULL DEFAULT 0
            );
            CREATE TABLE IF NOT EXISTS ecom_audit_log (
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


def _tok_hash(sku: str, copy: str) -> str:
    return hashlib.sha256(f"{sku}:{copy}".encode("utf-8")).hexdigest()


def _audit_hash(prev: str, user_id: str, action: str, status: str, detail: str) -> str:
    return hashlib.sha256(f"{prev}|{user_id}|{action}|{status}|{detail}".encode("utf-8")).hexdigest()


def verify_ecom_audit(db_path: Path | str) -> Tuple[bool, int]:
    init_ecom_db(db_path)
    with closing(sqlite3.connect(db_path)) as conn:
        rows = conn.execute(
            "SELECT user_id, action, status, detail, prev_hash, entry_hash FROM ecom_audit_log ORDER BY seq ASC"
        ).fetchall()
    expected = GENESIS_HASH
    for user_id, action, status, detail, prev, entry in rows:
        if prev != expected or _audit_hash(prev, user_id, action, status, detail) != entry:
            return False, len(rows)
        expected = entry
    return True, len(rows)


class EcommerceContentGraph:
    """基于 Argus 通用底座 + LangGraph StateGraph 的电商与内容运营编排引擎。"""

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
        init_ecom_db(self.db_path)
        self.llm = llm
        self.rule_engine = rule_engine or ecom_gates_mod.EcommerceRuleEngine()
        self.copy_gate = ecom_gates_mod.CopyComplianceSymbolicGate(self.rule_engine)
        self.policy_rag = policy_rag or ecom_rag_mod.EcomPolicyRAG.from_yaml()
        self._checkpointer = checkpointer if checkpointer is not None else MemorySaver()
        self._graph = self._compile_graph()

    def bind_checkpointer(self, saver: Any) -> None:
        self._checkpointer = saver
        self._graph = self._compile_graph()

    def issue_token(self, sku: str, copy: str) -> str:
        tok = secrets.token_hex(12)
        with closing(sqlite3.connect(self.db_path)) as conn:
            conn.execute(
                "INSERT INTO ecom_approval_tokens (token, payload_hash, consumed) VALUES (?, ?, 0)",
                (tok, _tok_hash(sku, copy)),
            )
            conn.commit()
        return tok

    def _consume_token(self, token: str, sku: str, copy: str) -> Tuple[bool, str]:
        with closing(sqlite3.connect(self.db_path)) as conn:
            cur = conn.execute(
                "UPDATE ecom_approval_tokens SET consumed = 1 WHERE token = ? AND payload_hash = ? AND consumed = 0",
                (token, _tok_hash(sku, copy)),
            )
            conn.commit()
            if cur.rowcount == 1:
                return True, ""
            row = conn.execute("SELECT consumed FROM ecom_approval_tokens WHERE token = ?", (token,)).fetchone()
        if row is None:
            return False, "审批令牌不存在"
        if row[0] == 1:
            return False, "审批令牌已使用，拒绝重复发布"
        return False, "审批令牌与当前文案不匹配"

    def _record_audit(self, user_id: str, action: str, status: str, detail: str) -> str:
        with closing(sqlite3.connect(self.db_path)) as conn:
            last = conn.execute("SELECT entry_hash FROM ecom_audit_log ORDER BY seq DESC LIMIT 1").fetchone()
            prev = last[0] if last else GENESIS_HASH
            entry = _audit_hash(prev, user_id, action, status, detail)
            conn.execute(
                "INSERT INTO ecom_audit_log (user_id, action, status, detail, prev_hash, entry_hash) "
                "VALUES (?, ?, ?, ?, ?, ?)",
                (user_id, action, status, detail, prev, entry),
            )
            conn.commit()
        return entry

    def _load_session(self, session_id: str, user_id: str) -> List[Dict[str, str]]:
        with closing(sqlite3.connect(self.db_path)) as conn:
            row = conn.execute(
                "SELECT user_id, history_json FROM ecom_sessions WHERE session_id = ?", (session_id,)
            ).fetchone()
        if row is None:
            return []
        if row[0] != user_id:
            raise PermissionError("无权访问其他运营人员的会话")
        return json.loads(row[1])

    def _save_session(self, session_id: str, user_id: str, history: List[Dict[str, str]]) -> None:
        with closing(sqlite3.connect(self.db_path)) as conn:
            conn.execute(
                """
                INSERT INTO ecom_sessions (session_id, user_id, history_json)
                VALUES (?, ?, ?)
                ON CONFLICT(session_id) DO UPDATE SET history_json=excluded.history_json
                WHERE ecom_sessions.user_id = excluded.user_id
                """,
                (session_id, user_id, json.dumps(history[-12:], ensure_ascii=False)),
            )
            conn.commit()

    def _compile_graph(self):
        builder = StateGraph(EcomState)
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

    def _node_aligner(self, state: EcomState) -> Dict[str, Any]:
        events = list(state.get("trace_events") or [])
        events.append({"kind": "progress", "node": "ALIGNER", "message": "正在核验运营人员会话归属"})
        try:
            history = self._load_session(state["thread_id"], state["user_id"])
        except PermissionError as exc:
            events.append({"kind": "reasoning", "node": "ALIGNER", "text": f"跨运营会话拦截: {exc}"})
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

    def _node_executor(self, state: EcomState) -> Dict[str, Any]:
        events = list(state.get("trace_events") or [])
        if state["mode"] == "policy_qa":
            events.append({"kind": "progress", "node": "EXECUTOR", "message": "正在检索广告法与平台合规规范"})
            hits = self.policy_rag.search(state.get("user_message") or "", top_k=3)
            events.append(
                {
                    "kind": "tool_io",
                    "node": "EXECUTOR",
                    "payload": {
                        "type": "AD_POLICY_RAG",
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

        events.append({"kind": "progress", "node": "EXECUTOR", "message": "正在执行违禁词、标价一致性与批量发布符号门禁"})
        candidate_copy = state["copy_input"]
        if self.llm is not None:
            try:
                candidate_copy = self.llm.generate(state["copy_input"])
            except Exception:
                candidate_copy = state["copy_input"]

        gate_ctx = {
            "copy": candidate_copy,
            "pim_price_yuan": state["pim_price_yuan"],
            "batch_publish": state.get("batch_publish", False),
            "batch_approved": False,
        }
        gate = self.copy_gate.evaluate(gate_ctx)
        events.append(
            {
                "kind": "tool_io",
                "node": "EXECUTOR",
                "payload": {
                    "type": "COPY_COMPLIANCE_GATE",
                    "sku": state["sku"],
                    "passed": gate.passed,
                    "error_code": gate.error_code,
                    "config_hash": gate.details.get("config_hash"),
                },
            }
        )

        if not gate.passed:
            need_human = bool(gate.details.get("need_human", False))
            confirm_token = (state.get("confirm_token") or "").strip()
            if need_human and confirm_token:
                ok, reason = self._consume_token(confirm_token, state["sku"], candidate_copy)
                if not ok:
                    return {
                        "current_step": "EXECUTOR",
                        "status": "blocked",
                        "redacted_fields": ["cost_yuan", "margin_rate"],
                        "raw_reply": f"已拦截：{reason}",
                        "trace_events": events,
                    }
            else:
                return {
                    "current_step": "EXECUTOR",
                    "status": "pending_human" if need_human else "blocked",
                    "is_awaiting_human": need_human,
                    "redacted_fields": ["cost_yuan", "margin_rate"],
                    "raw_reply": str(gate.reason or "文案未通过合规门禁"),
                    "trace_events": events,
                }

        with closing(sqlite3.connect(self.db_path)) as conn:
            cur = conn.execute(
                "INSERT INTO ecom_publications (sku, user_id, copy, status) VALUES (?, ?, ?, ?)",
                (state["sku"], state["user_id"], candidate_copy, "published"),
            )
            conn.commit()
            pub_id = int(cur.lastrowid)

        return {
            "current_step": "EXECUTOR",
            "status": "done",
            "pub_id": pub_id,
            "candidate_copy": candidate_copy,
            "redacted_fields": ["cost_yuan", "margin_rate"],
            "raw_reply": f"商品 {state['sku']} 文案审核通过：{candidate_copy}",
            "trace_events": events,
        }

    def _node_reporter(self, state: EcomState) -> Dict[str, Any]:
        events = list(state.get("trace_events") or [])
        events.append({"kind": "progress", "node": "REPORTER", "message": "正在执行审计归档与安全出站"})

        reply = state.get("raw_reply") or ""
        status = state.get("status") or "done"
        mode = state.get("mode") or "publish_copy"

        if mode != "auth":
            history = list(state.get("history") or []) + [{"role": "assistant", "content": reply}]
            self._save_session(state["thread_id"], state["user_id"], history)

        h = self._record_audit(
            state["user_id"],
            mode if mode != "auth" else "session_access",
            status,
            f"sku={state.get('sku', '')};pub={state.get('pub_id')};rules={self.rule_engine.config_hash}",
        )
        events.append({"kind": "answer", "node": "REPORTER", "text": reply})

        return {
            "current_step": "REPORTER",
            "public_reply": reply,
            "audit_hash": h,
            "messages": [HumanMessage(content=state.get("user_message") or "publish"), AIMessage(content=reply)],
            "trace_events": events,
        }

    def invoke_turn(self, initial: EcomState) -> EcomState:
        return self._graph.invoke(initial, config={"configurable": {"thread_id": initial["thread_id"]}})
