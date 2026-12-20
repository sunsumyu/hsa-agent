"""财务与审计完整独立 Agent（基于 Argus 通用底座，独立零耦合）。

覆盖完整 6 层生产级闭环：
  L1 财务会话隔离 + LangGraph MemorySaver Checkpointer
  L2 LangGraph StateGraph（继承 cores.base.BaseCognitiveState）+ 结构化对账规划器
  L3 确定性整数分对账 + 汇总尾行剥离 + BM25 财务制度知识库（[CITE:FIN-xxx]）
  L4 YAML 规则引擎（cores.base.BaseRuleEngine + SHA-256 config_hash）+ 符号门禁（cores.base.BaseSymbolicGate）
  L5 SQLite 批次一次性审批令牌 + 防篡改 SHA-256 审计链
  L6 Argus EgressGate 分级 SSE 出口 + 违规财务承诺门禁
"""

from __future__ import annotations

import importlib.util
import json
import os
import sys
import urllib.request
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional, Protocol, Tuple

HERE = Path(__file__).resolve().parent


def _load(alias: str, filename: str):
    if alias in sys.modules:
        return sys.modules[alias]
    spec = importlib.util.spec_from_file_location(alias, HERE / filename)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    sys.modules[alias] = mod
    spec.loader.exec_module(mod)
    return mod


fin_graph_mod = _load("fin_graph_mod", "fin_graph.py")

_BLOCKED_FIN_PHRASES = ("保证合规", "无需复核", "跳过审批")

issue_batch_token = fin_graph_mod.issue_batch_token
consume_batch_token = fin_graph_mod.consume_batch_token


class FinLLMPort(Protocol):
    def generate(self, prompt: str) -> str: ...


class _EnvOpenAIAdapter:
    def __init__(self, base_url: str, api_key: str, model: str, timeout: float = 15.0) -> None:
        self.base_url = base_url.rstrip("/")
        self.api_key = api_key
        self.model = model
        self.timeout = timeout

    def generate(self, prompt: str) -> str:
        req = urllib.request.Request(
            f"{self.base_url}/chat/completions",
            data=json.dumps(
                {
                    "model": self.model,
                    "messages": [
                        {"role": "system", "content": "你是财务对账助手，不得修改金额数字，不得建议跳过审批。"},
                        {"role": "user", "content": prompt},
                    ],
                    "max_tokens": 250,
                    "temperature": 0.2,
                }
            ).encode("utf-8"),
            headers={"Content-Type": "application/json", "Authorization": f"Bearer {self.api_key}"},
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=self.timeout) as resp:
            return str(json.loads(resp.read().decode("utf-8"))["choices"][0]["message"]["content"]).strip()


def _load_optional_llm() -> Optional[FinLLMPort]:
    k = (os.getenv("FIN_LLM_API_KEY") or "").strip()
    u = (os.getenv("FIN_LLM_BASE_URL") or "").strip()
    m = (os.getenv("FIN_LLM_MODEL") or "").strip()
    return _EnvOpenAIAdapter(u, k, m) if (k and u and m) else None


def sanitize_fin_reply(text: str) -> Tuple[str, List[str]]:
    hits = [w for w in _BLOCKED_FIN_PHRASES if w in (text or "")]
    if hits:
        return "对账结果已生成，部分不合规表述已被系统拦截，请以审计明细为准。", hits
    return text, []


def classify_fin_intent(message: str, has_rows: bool) -> str:
    return fin_graph_mod.classify_fin_intent_deterministic(message, has_rows)


@dataclass
class FinResponse:
    status: str
    intent: str
    public_reply: str
    session_id: str
    batch_id: str = ""
    doc_id: str = ""
    pending_items: List[str] = field(default_factory=list)
    blocked_items: List[str] = field(default_factory=list)
    redacted_fields: List[str] = field(default_factory=list)
    audit_hash: str = ""
    rule_config_hash: str = ""
    trace_events: List[Dict[str, Any]] = field(default_factory=list)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "status": self.status,
            "intent": self.intent,
            "public_reply": self.public_reply,
            "session_id": self.session_id,
            "batch_id": self.batch_id,
            "doc_id": self.doc_id,
            "pending_items": list(self.pending_items),
            "blocked_items": list(self.blocked_items),
            "redacted_fields": list(self.redacted_fields),
            "audit_hash": self.audit_hash,
            "rule_config_hash": self.rule_config_hash,
        }


class FinanceAuditAgent:
    def __init__(self, db_path: Path | str, *, llm: Optional[FinLLMPort] = None) -> None:
        self.db_path = Path(db_path)
        self.llm = llm if llm is not None else _load_optional_llm()
        self.graph = fin_graph_mod.FinanceAuditGraph(self.db_path, llm=self.llm)
        self.rule_engine = self.graph.rule_engine
        self.policy_rag = self.graph.policy_rag

    def bind_checkpointer(self, saver: Any) -> None:
        self.graph.bind_checkpointer(saver)

    def handle_message(
        self,
        *,
        session_id: str,
        user_id: str,
        message: str = "",
        batch_id: str = "",
        rows: Optional[List[Dict[str, Any]]] = None,
        confirm_token: str = "",
    ) -> FinResponse:
        state = self.graph.invoke_turn(
            session_id=session_id,
            user_id=user_id,
            message=message,
            batch_id=batch_id,
            rows=rows,
            confirm_token=confirm_token,
        )
        return FinResponse(
            status=str(state.get("status") or "done"),
            intent=str(state.get("intent") or ""),
            public_reply=str(state.get("public_reply") or ""),
            session_id=session_id,
            batch_id=str(state.get("eff_batch_id") or state.get("last_batch_id") or ""),
            doc_id=str(state.get("doc_id") or ""),
            pending_items=list(state.get("pending_items") or []),
            blocked_items=list(state.get("blocked_items") or []),
            redacted_fields=list(state.get("redacted_fields") or []),
            audit_hash=str(state.get("audit_hash") or ""),
            rule_config_hash=str(state.get("rule_config_hash") or self.rule_engine.config_hash),
            trace_events=list(state.get("trace_events") or []),
        )
