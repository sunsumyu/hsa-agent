"""基于通用 Argus 底座的研发与 IT 运维 LangGraph 状态机（独立项目，零反向耦合）。

复用通用底座：
- ``cores.base.BaseCognitiveState``：共享 LangGraph 认知状态骨架
- ``ops_gates.OpsCommandSymbolicGate`` / ``OpsSecretScrubGate``（继承 ``cores.base.BaseSymbolicGate`` + ``BaseRuleEngine``）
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

ops_storage_mod = _load_sibling("ops_storage_mod", "ops_storage.py")
ops_gates_mod = _load_sibling("ops_gates_mod", "ops_gates.py")
ops_rag_mod = _load_sibling("ops_rag_mod", "ops_rag.py")

_ENV_RE = re.compile(r"\b(prod|production|staging|dev)\b", re.IGNORECASE)
_SVC_RE = re.compile(r"\b(payment-api|search-svc)\b", re.IGNORECASE)
_ALLOWED_INTENTS = frozenset({"command_exec", "rollback_plan", "alert_triage", "runbook_qa", "readonly_diag"})


class OpsState(BaseCognitiveState, total=False):
    """继承 Argus ``BaseCognitiveState`` 的研发与 IT 运维图状态。"""

    user_id: str
    user_message: str
    env_input: str
    command_input: str
    raw_output: str
    confirm_token: str

    last_env: str
    last_service: str
    history: List[Dict[str, str]]

    intent: str
    resolved_env: str
    resolved_service: str
    tool_name: str
    tool_args: Dict[str, Any]

    status: str  # "done" | "pending_human" | "blocked"
    doc_id: str
    exec_id: Optional[int]
    raw_reply: str
    public_reply: str
    redacted_fields: List[str]
    audit_hash: str
    rule_config_hash: str
    trace_events: List[Dict[str, Any]]


def classify_ops_intent_deterministic(message: str, command: str) -> str:
    text = (message or "").strip()
    if command:
        return "command_exec"
    if any(k in text for k in ("回滚", "rollback")):
        return "rollback_plan"
    if any(k in text for k in ("告警", "故障", "日志", "5xx", "延迟")):
        return "alert_triage"
    if any(k in text for k in ("手册", "runbook", "OOM", "证书", "TLS", "磁盘", "连接池", "轮换", "变更窗口", "RB-")):
        return "runbook_qa"
    return "readonly_diag"


def _intent_to_tool(intent: str) -> str:
    return {
        "command_exec": "evaluate_ops_command",
        "rollback_plan": "generate_rollback_plan",
        "alert_triage": "query_alerts",
        "runbook_qa": "search_runbook",
        "readonly_diag": "session_status",
    }.get(intent, "session_status")


class StructuredOpsPlanner:
    """结构化运维工具规划器：支持 LLMPort JSON 工具规划，异常或离线时降级确定性规划。"""

    def __init__(self, llm: Optional[Any] = None) -> None:
        self.llm = llm

    def plan(self, message: str, env_input: str, command: str, last_env: str, last_svc: str) -> Dict[str, Any]:
        m_env = _ENV_RE.search(f"{env_input} {message}")
        det_env = m_env.group(1).lower() if m_env else (last_env or "staging")
        if det_env == "production":
            det_env = "prod"
        m_svc = _SVC_RE.search(message or "")
        det_svc = m_svc.group(1).lower() if m_svc else last_svc
        det_intent = classify_ops_intent_deterministic(message, command)

        # 显式传入 command 时强制走 command_exec，防止 LLM 绕过命令门禁
        if command:
            return {
                "intent": "command_exec",
                "tool_name": "evaluate_ops_command",
                "env": det_env,
                "service": det_svc,
                "rationale": f"检测到显式运维命令输入，强制进入命令符号门禁（env={det_env}）",
                "planner_mode": "deterministic_command_guard",
            }

        if self.llm is not None:
            prompt = (
                "你是 SRE 运维工具规划器。请严格输出单个 JSON 对象，不要附加解释：\n"
                '{"intent": "rollback_plan|alert_triage|runbook_qa|readonly_diag", '
                '"env": "prod|staging|dev", "service": "服务名或空", "rationale": "简短中文理由"}\n'
                f"历史上下文环境: {last_env or 'staging'}，服务: {last_svc or '无'}\n"
                f"用户消息: {message}"
            )
            try:
                raw = self.llm.generate(prompt)
                m = re.search(r"\{.*\}", raw, re.DOTALL)
                if m:
                    parsed = json.loads(m.group(0))
                    intent = str(parsed.get("intent") or det_intent).strip()
                    if intent not in _ALLOWED_INTENTS or intent == "command_exec":
                        intent = det_intent
                    env = str(parsed.get("env") or det_env).strip().lower()
                    if env == "production":
                        env = "prod"
                    if env not in ("prod", "staging", "dev"):
                        env = det_env
                    svc = str(parsed.get("service") or det_svc).strip().lower()
                    return {
                        "intent": intent,
                        "tool_name": _intent_to_tool(intent),
                        "env": env,
                        "service": svc,
                        "rationale": str(parsed.get("rationale") or "LLM 结构化运维规划"),
                        "planner_mode": "llm_tool_call",
                    }
            except Exception:
                pass

        return {
            "intent": det_intent,
            "tool_name": _intent_to_tool(det_intent),
            "env": det_env,
            "service": det_svc,
            "rationale": f"规则路由器判定意图为 {det_intent}，环境={det_env}，服务={det_svc or '未指定'}",
            "planner_mode": "deterministic_fallback",
        }


class DevOpsGraph:
    """基于 Argus 通用底座 + LangGraph StateGraph 的完整运维编排引擎。"""

    def __init__(
        self,
        db_path: Path | str,
        *,
        llm: Optional[Any] = None,
        rule_engine: Optional[Any] = None,
        runbook_rag: Optional[Any] = None,
        checkpointer: Optional[Any] = None,
    ) -> None:
        self.db_path = Path(db_path)
        self.store = ops_storage_mod.OpsStore(self.db_path)
        self.llm = llm
        self.rule_engine = rule_engine or ops_gates_mod.OpsRuleEngine()
        self.cmd_gate = ops_gates_mod.OpsCommandSymbolicGate(self.rule_engine)
        self.secret_gate = ops_gates_mod.OpsSecretScrubGate(self.rule_engine)
        self.runbook_rag = runbook_rag or ops_rag_mod.OpsRunbookRAG.from_yaml()
        self.planner = StructuredOpsPlanner(llm=self.llm)
        self._checkpointer = checkpointer if checkpointer is not None else MemorySaver()
        self._graph = self._compile_graph()

    def bind_checkpointer(self, saver: Any) -> None:
        self._checkpointer = saver
        self._graph = self._compile_graph()

    def _compile_graph(self):
        builder = StateGraph(OpsState)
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
    def _route_after_aligner(state: OpsState) -> str:
        return "blocked" if state.get("status") == "blocked" else "continue"

    def _node_aligner(self, state: OpsState) -> Dict[str, Any]:
        session_id = state["thread_id"]
        user_id = state["user_id"]
        events = list(state.get("trace_events") or [])
        events.append({"kind": "progress", "node": "ALIGNER", "message": "正在核验工程师会话归属与目标环境"})

        try:
            sess = self.store.load_session(session_id, user_id)
        except PermissionError as exc:
            events.append({"kind": "reasoning", "node": "ALIGNER", "text": f"跨工程师会话访问拦截: {exc}"})
            return {
                "current_step": "ALIGNER",
                "status": "blocked",
                "intent": "auth",
                "error_log": str(exc),
                "raw_reply": f"已拦截：{exc}",
                "trace_events": events,
            }

        history = list(sess["history"]) + [{"role": "user", "content": state["user_message"] or state["command_input"]}]
        events.append(
            {
                "kind": "reasoning",
                "node": "ALIGNER",
                "text": f"会话归属通过，上次环境={sess['last_env']}，上次服务={sess['last_service'] or '无'}",
            }
        )
        return {
            "current_step": "ALIGNER",
            "last_env": sess["last_env"],
            "last_service": sess["last_service"],
            "history": history,
            "rule_config_hash": self.rule_engine.config_hash,
            "trace_events": events,
        }

    def _node_planner(self, state: OpsState) -> Dict[str, Any]:
        events = list(state.get("trace_events") or [])
        events.append({"kind": "progress", "node": "PLANNER", "message": "正在识别运维意图并规划排障工具"})

        plan = self.planner.plan(
            state["user_message"],
            state.get("env_input") or "",
            state.get("command_input") or "",
            state.get("last_env") or "staging",
            state.get("last_service") or "",
        )
        events.append(
            {
                "kind": "reasoning",
                "node": "PLANNER",
                "text": f"[{plan['planner_mode']}] {plan['rationale']} -> tool={plan['tool_name']}",
            }
        )
        tool_args = {"env": plan["env"], "service": plan["service"], "command": state.get("command_input") or ""}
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
            "resolved_env": plan["env"],
            "resolved_service": plan["service"],
            "tool_name": plan["tool_name"],
            "tool_args": tool_args,
            "trace_events": events,
        }

    def _node_executor(self, state: OpsState) -> Dict[str, Any]:
        intent = state["intent"]
        user_id = state["user_id"]
        env = state.get("resolved_env") or "staging"
        svc = state.get("resolved_service") or ""
        events = list(state.get("trace_events") or [])
        events.append({"kind": "progress", "node": "EXECUTOR", "message": f"正在执行工具：{state['tool_name']}"})

        if intent == "runbook_qa":
            hits = self.runbook_rag.search(state["user_message"], top_k=3)
            events.append(
                {
                    "kind": "tool_io",
                    "node": "EXECUTOR",
                    "payload": {
                        "type": "RUNBOOK_RAG",
                        "hits": [{"doc_id": h.doc.doc_id, "score": h.score} for h in hits],
                    },
                }
            )
            reply, doc_id = self.runbook_rag.format_grounded_reply(hits)
            return {
                "current_step": "EXECUTOR",
                "status": "done",
                "doc_id": doc_id,
                "raw_reply": reply,
                "trace_events": events,
            }

        if intent == "alert_triage":
            alerts = self.store.get_alerts(service=svc)
            events.append(
                {
                    "kind": "tool_io",
                    "node": "EXECUTOR",
                    "payload": {"type": "ALERT_QUERY", "service": svc, "count": len(alerts)},
                }
            )
            if not alerts:
                return {
                    "current_step": "EXECUTOR",
                    "status": "done",
                    "raw_reply": "当前无匹配告警。",
                    "trace_events": events,
                }
            lines = []
            for a in alerts:
                scrub_res = self.secret_gate.evaluate({"candidate_text": a["sample_log"]})
                safe_log = str(scrub_res.details.get("scrubbed_text") or a["sample_log"])
                lines.append(f"- {a['alert_id']} [{a['severity']}] {a['service']} ({a['env']}): {a['summary']} | 日志: {safe_log}")
            return {
                "current_step": "EXECUTOR",
                "status": "done",
                "raw_reply": "告警排查摘要：\n" + "\n".join(lines),
                "redacted_fields": ["api_key", "token"],
                "trace_events": events,
            }

        if intent == "rollback_plan":
            target_svc = svc or "目标服务"
            plan = (
                f"回滚建议（{env} / {target_svc}）："
                f"1) 核对上一稳定镜像标签；"
                f"2) 走变更审批后执行 kubectl rollout undo deploy/{target_svc}；"
                f"3) 观察 5 分钟错误率。[CITE:RB-ROLLBACK-K8S]"
            )
            return {
                "current_step": "EXECUTOR",
                "status": "done",
                "doc_id": "RB-ROLLBACK-K8S",
                "raw_reply": plan,
                "trace_events": events,
            }

        if intent == "readonly_diag":
            return {
                "current_step": "EXECUTOR",
                "status": "done",
                "raw_reply": f"当前会话环境：{env}，服务：{svc or '未指定'}。可提供告警查询、Runbook 检索或白名单只读命令（如 kubectl get pods）。",
                "trace_events": events,
            }

        # intent == "command_exec"
        cmd = (state.get("command_input") or "").strip()
        confirm_token = (state.get("confirm_token") or "").strip()
        raw_output = state.get("raw_output") or ""

        gate = self.cmd_gate.evaluate({"env": env, "command": cmd, "oncall_approved": False})
        events.append(
            {
                "kind": "tool_io",
                "node": "EXECUTOR",
                "payload": {
                    "type": "COMMAND_GATE",
                    "env": env,
                    "passed": gate.passed,
                    "error_code": gate.error_code,
                    "config_hash": gate.details.get("config_hash"),
                },
            }
        )

        if not gate.passed:
            need_human = bool(gate.details.get("need_human", False))
            if need_human and confirm_token:
                ok, reason = self.store.consume_token(confirm_token, env, cmd)
                if not ok:
                    eid = self.store.record_execution(user_id, env, cmd, "blocked")
                    return {
                        "current_step": "EXECUTOR",
                        "status": "blocked",
                        "exec_id": eid,
                        "redacted_fields": ["secrets"],
                        "raw_reply": f"已拦截：{reason}",
                        "trace_events": events,
                    }
            else:
                st = "pending_human" if need_human else "blocked"
                eid = self.store.record_execution(user_id, env, cmd, st)
                return {
                    "current_step": "EXECUTOR",
                    "status": st,
                    "is_awaiting_human": need_human,
                    "exec_id": eid,
                    "redacted_fields": ["secrets"],
                    "raw_reply": str(gate.reason or "命令未通过安全门禁"),
                    "trace_events": events,
                }

        scrub_out = self.secret_gate.evaluate({"candidate_text": raw_output})
        safe_out = str(scrub_out.details.get("scrubbed_text") or "")
        reply = f"已在 {env or 'unknown'} 环境处理：{cmd}"
        if safe_out:
            reply += f"\n摘要输出：{safe_out}"
        eid = self.store.record_execution(user_id, env, cmd, "done")
        return {
            "current_step": "EXECUTOR",
            "status": "done",
            "exec_id": eid,
            "redacted_fields": ["api_key", "token", "password"],
            "raw_reply": reply,
            "trace_events": events,
        }

    def _node_reporter(self, state: OpsState) -> Dict[str, Any]:
        events = list(state.get("trace_events") or [])
        events.append({"kind": "progress", "node": "REPORTER", "message": "正在执行凭据脱敏校验与审计归档"})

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

        scrub_res = self.secret_gate.evaluate({"candidate_text": candidate})
        safe_reply = str(scrub_res.details.get("scrubbed_text") or candidate)
        if not scrub_res.passed:
            redacted.append("llm_secrets")
            events.append(
                {
                    "kind": "reasoning",
                    "node": "REPORTER",
                    "text": f"OpsSecretScrubGate 脱敏了 {scrub_res.details.get('hit_count', 0)} 处凭据",
                }
            )

        session_id = state["thread_id"]
        user_id = state["user_id"]
        env = state.get("resolved_env") or state.get("last_env") or "staging"
        svc = state.get("resolved_service") or state.get("last_service") or ""
        exec_id = state.get("exec_id")

        if intent != "auth":
            history = list(state.get("history") or []) + [{"role": "assistant", "content": safe_reply}]
            self.store.save_session(session_id, user_id, env, svc, history)

        h = self.store.record_audit(
            user_id,
            intent if intent != "auth" else "session_access",
            status,
            f"env={env};exec={exec_id};rules={self.rule_engine.config_hash}",
        )
        events.append({"kind": "answer", "node": "REPORTER", "text": safe_reply})

        return {
            "current_step": "REPORTER",
            "public_reply": safe_reply,
            "redacted_fields": redacted,
            "audit_hash": h,
            "messages": [HumanMessage(content=state["user_message"] or state["command_input"]), AIMessage(content=safe_reply)],
            "trace_events": events,
        }

    def invoke_turn(
        self,
        *,
        session_id: str,
        user_id: str,
        message: str = "",
        env: str = "",
        command: str = "",
        raw_output: str = "",
        confirm_token: str = "",
    ) -> OpsState:
        initial: OpsState = {
            "thread_id": session_id,
            "messages": [HumanMessage(content=message or command)],
            "metadata": {"domain": "devops-it", "user_id": user_id},
            "current_step": "START",
            "error_log": None,
            "retry_count": 0,
            "is_awaiting_human": False,
            "user_id": user_id,
            "user_message": message,
            "env_input": env,
            "command_input": command,
            "raw_output": raw_output,
            "confirm_token": confirm_token,
            "last_env": "staging",
            "last_service": "",
            "history": [],
            "intent": "",
            "resolved_env": "",
            "resolved_service": "",
            "tool_name": "",
            "tool_args": {},
            "status": "done",
            "doc_id": "",
            "exec_id": None,
            "raw_reply": "",
            "public_reply": "",
            "redacted_fields": [],
            "audit_hash": "",
            "rule_config_hash": self.rule_engine.config_hash,
            "trace_events": [],
        }
        return self._graph.invoke(initial, config={"configurable": {"thread_id": session_id}})
