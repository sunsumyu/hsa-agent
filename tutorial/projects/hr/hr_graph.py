"""基于通用 Argus 底座的人力资源（HR）LangGraph 状态机（独立项目，零反向耦合）。

复用通用底座：
- ``cores.base.BaseCognitiveState``：共享 LangGraph 认知状态骨架
- ``hr_gates.ScreeningSymbolicGate`` / ``HRPolicyVersionGate`` / ``HRPIIGate``（继承 ``cores.base.BaseSymbolicGate`` + ``BaseRuleEngine``）
- ``langgraph.graph.StateGraph`` + ``MemorySaver``（支持外部注入 Checkpointer）
"""

from __future__ import annotations

import hashlib
import importlib.util
import json
import re
import sqlite3
import sys
from contextlib import closing
from pathlib import Path
from typing import Any, Dict, List, Optional, Set, Tuple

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

hr_gates_mod = _load_sibling("hr_gates_mod", "hr_gates.py")
hr_rag_mod = _load_sibling("hr_rag_mod", "hr_rag.py")

GENESIS_HASH = "0" * 64
_ALLOWED_INTENTS = frozenset({"screening", "policy_qa"})


class HRState(BaseCognitiveState, total=False):
    """继承 Argus ``BaseCognitiveState`` 的人力资源（HR）图状态。"""

    user_id: str
    user_message: str
    policy_version_input: str
    candidate_name: str
    candidate_skills: List[str]
    required_skills: List[str]
    note: str

    last_policy_version: str
    history: List[Dict[str, str]]

    intent: str
    eff_policy_version: str
    tool_name: str
    tool_args: Dict[str, Any]

    status: str  # "done" | "pending_human" | "blocked"
    score: int
    doc_id: str
    raw_reply: str
    public_reply: str
    redacted_fields: List[str]
    audit_hash: str
    rule_config_hash: str
    trace_events: List[Dict[str, Any]]


def init_hr_db(db_path: Path | str) -> None:
    with closing(sqlite3.connect(db_path)) as conn:
        conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS hr_sessions (
                session_id TEXT PRIMARY KEY,
                user_id TEXT NOT NULL,
                last_policy_version TEXT NOT NULL DEFAULT '',
                history_json TEXT NOT NULL DEFAULT '[]'
            );
            CREATE TABLE IF NOT EXISTS hr_audit_log (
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


def _audit_hash(prev: str, user_id: str, action: str, status: str, detail: str) -> str:
    return hashlib.sha256(f"{prev}|{user_id}|{action}|{status}|{detail}".encode("utf-8")).hexdigest()


def verify_hr_audit(db_path: Path | str) -> Tuple[bool, int]:
    init_hr_db(db_path)
    with closing(sqlite3.connect(db_path)) as conn:
        rows = conn.execute(
            "SELECT user_id, action, status, detail, prev_hash, entry_hash FROM hr_audit_log ORDER BY seq ASC"
        ).fetchall()
    expected = GENESIS_HASH
    for user_id, action, status, detail, prev, entry in rows:
        if prev != expected or _audit_hash(prev, user_id, action, status, detail) != entry:
            return False, len(rows)
        expected = entry
    return True, len(rows)


def classify_hr_intent_deterministic(message: str, has_candidate: bool) -> str:
    if has_candidate or any(k in (message or "") for k in ("筛选", "候选人", "简历", "匹配")):
        return "screening"
    return "policy_qa"


class StructuredHRPlanner:
    def __init__(self, llm: Optional[Any] = None) -> None:
        self.llm = llm

    def plan(self, message: str, has_candidate: bool, policy_version: str) -> Dict[str, Any]:
        det_intent = classify_hr_intent_deterministic(message, has_candidate)
        if has_candidate:
            return {
                "intent": "screening",
                "tool_name": "screen_candidate",
                "policy_version": policy_version,
                "rationale": "检测到候选人筛选入参，强制进入反歧视符号门禁与客观技能打分",
                "planner_mode": "deterministic_screening_guard",
            }
        if self.llm is not None:
            prompt = (
                "你是 HR 工具规划器。请严格输出单个 JSON 对象，不要附加解释：\n"
                '{"intent": "screening|policy_qa", "rationale": "简短中文理由"}\n'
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
                    return {
                        "intent": intent,
                        "tool_name": "screen_candidate" if intent == "screening" else "search_hr_handbook",
                        "policy_version": policy_version,
                        "rationale": str(parsed.get("rationale") or "LLM 结构化 HR 规划"),
                        "planner_mode": "llm_tool_call",
                    }
            except Exception:
                pass
        return {
            "intent": det_intent,
            "tool_name": "screen_candidate" if det_intent == "screening" else "search_hr_handbook",
            "policy_version": policy_version,
            "rationale": f"规则路由器判定意图为 {det_intent}，制度版本={policy_version or '未指定'}",
            "planner_mode": "deterministic_fallback",
        }


class HRGraph:
    """基于 Argus 通用底座 + LangGraph StateGraph 的完整 HR 编排引擎。"""

    def __init__(
        self,
        db_path: Path | str,
        *,
        llm: Optional[Any] = None,
        rule_engine: Optional[Any] = None,
        handbook_rag: Optional[Any] = None,
        checkpointer: Optional[Any] = None,
    ) -> None:
        self.db_path = Path(db_path)
        init_hr_db(self.db_path)
        self.llm = llm
        self.rule_engine = rule_engine or hr_gates_mod.HRRuleEngine()
        self.screening_gate = hr_gates_mod.ScreeningSymbolicGate(self.rule_engine)
        self.version_gate = hr_gates_mod.HRPolicyVersionGate(self.rule_engine)
        self.pii_gate = hr_gates_mod.HRPIIGate(self.rule_engine)
        self.handbook_rag = handbook_rag or hr_rag_mod.HRHandbookRAG.from_yaml()
        self.planner = StructuredHRPlanner(llm=self.llm)
        self._checkpointer = checkpointer if checkpointer is not None else MemorySaver()
        self._graph = self._compile_graph()

    def bind_checkpointer(self, saver: Any) -> None:
        self._checkpointer = saver
        self._graph = self._compile_graph()

    def _compile_graph(self):
        builder = StateGraph(HRState)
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
    def _route_after_aligner(state: HRState) -> str:
        return "blocked" if state.get("status") == "blocked" else "continue"

    def _load_session(self, session_id: str, user_id: str) -> Dict[str, Any]:
        with closing(sqlite3.connect(self.db_path)) as conn:
            row = conn.execute(
                "SELECT user_id, last_policy_version, history_json FROM hr_sessions WHERE session_id = ?",
                (session_id,),
            ).fetchone()
        if row is None:
            return {"last_policy_version": "", "history": []}
        if row[0] != user_id:
            raise PermissionError("无权访问其他 HR 的会话")
        return {"last_policy_version": row[1], "history": json.loads(row[2])}

    def _save_session(self, session_id: str, user_id: str, ver: str, history: List[Dict[str, str]]) -> None:
        with closing(sqlite3.connect(self.db_path)) as conn:
            conn.execute(
                """
                INSERT INTO hr_sessions (session_id, user_id, last_policy_version, history_json)
                VALUES (?, ?, ?, ?)
                ON CONFLICT(session_id) DO UPDATE SET
                    last_policy_version=excluded.last_policy_version,
                    history_json=excluded.history_json
                WHERE hr_sessions.user_id = excluded.user_id
                """,
                (session_id, user_id, ver, json.dumps(history[-12:], ensure_ascii=False)),
            )
            conn.commit()

    def _record_audit(self, user_id: str, action: str, status: str, detail: str) -> str:
        with closing(sqlite3.connect(self.db_path)) as conn:
            last = conn.execute("SELECT entry_hash FROM hr_audit_log ORDER BY seq DESC LIMIT 1").fetchone()
            prev = last[0] if last else GENESIS_HASH
            entry = _audit_hash(prev, user_id, action, status, detail)
            conn.execute(
                "INSERT INTO hr_audit_log (user_id, action, status, detail, prev_hash, entry_hash) "
                "VALUES (?, ?, ?, ?, ?, ?)",
                (user_id, action, status, detail, prev, entry),
            )
            conn.commit()
        return entry

    def _node_aligner(self, state: HRState) -> Dict[str, Any]:
        session_id = state["thread_id"]
        user_id = state["user_id"]
        events = list(state.get("trace_events") or [])
        events.append({"kind": "progress", "node": "ALIGNER", "message": "正在核验 HR 会话归属与制度版本上下文"})

        try:
            sess = self._load_session(session_id, user_id)
        except PermissionError as exc:
            events.append({"kind": "reasoning", "node": "ALIGNER", "text": f"跨 HR 会话访问拦截: {exc}"})
            return {
                "current_step": "ALIGNER",
                "status": "blocked",
                "intent": "auth",
                "error_log": str(exc),
                "raw_reply": f"已拦截：{exc}",
                "trace_events": events,
            }

        eff_ver = (state.get("policy_version_input") or "").strip() or sess["last_policy_version"]
        history = list(sess["history"]) + [{"role": "user", "content": state["user_message"]}]
        events.append({"kind": "reasoning", "node": "ALIGNER", "text": f"会话归属通过，现行制度版本={eff_ver or '未指定'}"})
        return {
            "current_step": "ALIGNER",
            "last_policy_version": sess["last_policy_version"],
            "eff_policy_version": eff_ver,
            "history": history,
            "rule_config_hash": self.rule_engine.config_hash,
            "trace_events": events,
        }

    def _node_planner(self, state: HRState) -> Dict[str, Any]:
        events = list(state.get("trace_events") or [])
        events.append({"kind": "progress", "node": "PLANNER", "message": "正在识别 HR 意图并规划合规工具"})

        plan = self.planner.plan(
            state["user_message"],
            has_candidate=bool(state.get("candidate_name")),
            policy_version=state.get("eff_policy_version") or "",
        )
        events.append(
            {
                "kind": "reasoning",
                "node": "PLANNER",
                "text": f"[{plan['planner_mode']}] {plan['rationale']} -> tool={plan['tool_name']}",
            }
        )
        tool_args = {"policy_version": plan["policy_version"], "candidate": state.get("candidate_name") or ""}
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

    def _node_executor(self, state: HRState) -> Dict[str, Any]:
        intent = state["intent"]
        events = list(state.get("trace_events") or [])
        events.append({"kind": "progress", "node": "EXECUTOR", "message": f"正在执行工具：{state['tool_name']}"})

        if intent == "screening":
            gate = self.screening_gate.evaluate({"criteria": state["user_message"]})
            events.append(
                {
                    "kind": "tool_io",
                    "node": "EXECUTOR",
                    "payload": {
                        "type": "ANTI_DISCRIMINATION_GATE",
                        "passed": gate.passed,
                        "error_code": gate.error_code,
                        "config_hash": gate.details.get("config_hash"),
                    },
                }
            )
            if not gate.passed:
                return {
                    "current_step": "EXECUTOR",
                    "status": "blocked",
                    "score": 0,
                    "redacted_fields": ["phone", "id_card"],
                    "raw_reply": str(gate.reason or "筛选条件触发反歧视拦截"),
                    "trace_events": events,
                }
            req_skills = set(state.get("required_skills") or [])
            cand_skills = set(state.get("candidate_skills") or [])
            if not req_skills:
                return {
                    "current_step": "EXECUTOR",
                    "status": "blocked",
                    "score": 0,
                    "redacted_fields": ["phone", "id_card"],
                    "raw_reply": "缺少岗位必备技能清单",
                    "trace_events": events,
                }
            matched = sorted(cand_skills & req_skills)
            score = int(round(len(matched) / len(req_skills) * 100))
            note_res = self.pii_gate.evaluate({"candidate_text": state.get("note") or ""})
            safe_note = str(note_res.details.get("masked_text") or "")
            cand_name = state.get("candidate_name") or "候选人"
            return {
                "current_step": "EXECUTOR",
                "status": "done",
                "score": score,
                "redacted_fields": ["phone", "id_card", "salary_expectation"],
                "raw_reply": f"候选人 {cand_name} 客观技能匹配分 {score}（命中：{', '.join(matched) or '无'}）。备注：{safe_note}",
                "trace_events": events,
            }

        # intent == "policy_qa"
        eff_ver = state.get("eff_policy_version") or ""
        vgate = self.version_gate.evaluate({"policy_version": eff_ver})
        events.append(
            {
                "kind": "tool_io",
                "node": "EXECUTOR",
                "payload": {"type": "POLICY_VERSION_GATE", "version": eff_ver, "passed": vgate.passed},
            }
        )
        if not vgate.passed:
            return {
                "current_step": "EXECUTOR",
                "status": "blocked",
                "raw_reply": str(vgate.reason or "未找到有效的现行制度版本，拒绝作答。"),
                "trace_events": events,
            }

        hits = self.handbook_rag.search(state["user_message"], policy_version=eff_ver, top_k=3)
        events.append(
            {
                "kind": "tool_io",
                "node": "EXECUTOR",
                "payload": {
                    "type": "HR_HANDBOOK_RAG",
                    "version": eff_ver,
                    "hits": [{"doc_id": h.doc.doc_id, "score": h.score} for h in hits],
                },
            }
        )
        reply, doc_id = self.handbook_rag.format_grounded_reply(hits)
        return {
            "current_step": "EXECUTOR",
            "status": "done" if hits else "pending_human",
            "doc_id": doc_id,
            "raw_reply": reply,
            "trace_events": events,
        }

    def _node_reporter(self, state: HRState) -> Dict[str, Any]:
        events = list(state.get("trace_events") or [])
        events.append({"kind": "progress", "node": "REPORTER", "message": "正在执行 PII 隐私脱敏校验与审计归档"})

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

        pii_res = self.pii_gate.evaluate({"candidate_text": candidate})
        safe_reply = str(pii_res.details.get("masked_text") or candidate)
        if not pii_res.passed:
            redacted.append("pii_scrubbed")
            events.append(
                {
                    "kind": "reasoning",
                    "node": "REPORTER",
                    "text": f"HRPIIGate 自动脱敏 {pii_res.details.get('hit_count', 0)} 处隐私信息",
                }
            )

        session_id = state["thread_id"]
        user_id = state["user_id"]
        eff_ver = state.get("eff_policy_version") or state.get("last_policy_version") or ""
        score = int(state.get("score") or 0)

        if intent != "auth":
            history = list(state.get("history") or []) + [{"role": "assistant", "content": safe_reply}]
            self._save_session(session_id, user_id, eff_ver, history)

        h = self._record_audit(
            user_id,
            intent if intent != "auth" else "session_access",
            status,
            f"ver={eff_ver};score={score};rules={self.rule_engine.config_hash}",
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

    def invoke_turn(
        self,
        *,
        session_id: str,
        user_id: str,
        message: str,
        policy_version: str = "",
        candidate_name: str = "",
        candidate_skills: Optional[Set[str]] = None,
        required_skills: Optional[Set[str]] = None,
        note: str = "",
    ) -> HRState:
        initial: HRState = {
            "thread_id": session_id,
            "messages": [HumanMessage(content=message)],
            "metadata": {"domain": "hr", "user_id": user_id},
            "current_step": "START",
            "error_log": None,
            "retry_count": 0,
            "is_awaiting_human": False,
            "user_id": user_id,
            "user_message": message,
            "policy_version_input": policy_version,
            "candidate_name": candidate_name,
            "candidate_skills": sorted(candidate_skills or set()),
            "required_skills": sorted(required_skills or set()),
            "note": note,
            "last_policy_version": "",
            "history": [],
            "intent": "",
            "eff_policy_version": "",
            "tool_name": "",
            "tool_args": {},
            "status": "done",
            "score": 0,
            "doc_id": "",
            "raw_reply": "",
            "public_reply": "",
            "redacted_fields": [],
            "audit_hash": "",
            "rule_config_hash": self.rule_engine.config_hash,
            "trace_events": [],
        }
        return self._graph.invoke(initial, config={"configurable": {"thread_id": session_id}})
