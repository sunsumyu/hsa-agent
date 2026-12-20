"""完整销售与营销（CRM）Agent（基于 Argus 通用底座，独立零耦合）。

覆盖完整 6 层生产级闭环：
  L1 销售会话隔离 + 客户归属隔离 + LangGraph MemorySaver Checkpointer
  L2 LangGraph StateGraph（继承 cores.base.BaseCognitiveState）+ 结构化工具规划器
  L3 SQLite 线索/价格表/报价草稿/退订名单 + BM25 销售话术与定价政策检索（[CITE:PB-xxx]）
  L4 YAML 规则引擎（cores.base.BaseRuleEngine + SHA-256 config_hash）+ 符号门禁（cores.base.BaseSymbolicGate）
  L5 SQLite 一次性审批令牌（超权限折扣 / 超 100 人群发）
  L6 Argus EgressGate 分级 SSE 出口 + 防夸大承诺/防泄底价门禁 + SHA-256 审计链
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


def _load_sibling(alias: str, filename: str):
    if alias in sys.modules:
        return sys.modules[alias]
    spec = importlib.util.spec_from_file_location(alias, HERE / filename)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    sys.modules[alias] = mod
    spec.loader.exec_module(mod)
    return mod


crm_graph_mod = _load_sibling("crm_graph_mod", "crm_graph.py")
crm_gates_mod = _load_sibling("crm_gates_mod", "crm_gates.py")

_BLOCKED_CLAIM_WORDS = ("保证稳赚", "全网最低", "成本底价", "内部最低价")


class CRMLLMPort(Protocol):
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
                        {"role": "system", "content": "你是企业销售助手，只基于已核实数据写简短跟进草稿，不得承诺稳赚或泄露成本底价。"},
                        {"role": "user", "content": prompt},
                    ],
                    "max_tokens": 600,
                    "temperature": 0.2,
                }
            ).encode("utf-8"),
            headers={"Content-Type": "application/json", "Authorization": f"Bearer {self.api_key}"},
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=self.timeout) as resp:
            return str(json.loads(resp.read().decode("utf-8"))["choices"][0]["message"]["content"]).strip()


def _load_optional_llm() -> Optional[CRMLLMPort]:
    k = (os.getenv("CRM_LLM_API_KEY") or "").strip()
    u = (os.getenv("CRM_LLM_BASE_URL") or "").strip()
    m = (os.getenv("CRM_LLM_MODEL") or "").strip()
    return _EnvOpenAIAdapter(u, k, m) if (k and u and m) else None


def classify_crm_intent(message: str) -> str:
    return crm_graph_mod.classify_crm_intent_deterministic(message)


def sanitize_crm_reply(text: str) -> Tuple[str, List[str]]:
    hits = [w for w in _BLOCKED_CLAIM_WORDS if w in (text or "")]
    if hits:
        return "报价与营销内容已生成，涉及底价或承诺性表述已由系统拦截，请人工复核。", hits
    return text, []


@dataclass
class CRMResponse:
    status: str
    intent: str
    public_reply: str
    session_id: str
    customer_id: str = ""
    quote_id: Optional[int] = None
    doc_id: str = ""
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
            "customer_id": self.customer_id,
            "quote_id": self.quote_id,
            "doc_id": self.doc_id,
            "redacted_fields": list(self.redacted_fields),
            "audit_hash": self.audit_hash,
            "rule_config_hash": self.rule_config_hash,
        }


class SalesCRMAgent:
    def __init__(self, db_path: Path | str, *, llm: Optional[CRMLLMPort] = None) -> None:
        self.db_path = Path(db_path)
        self.llm = llm if llm is not None else _load_optional_llm()
        self.graph = crm_graph_mod.SalesCRMGraph(self.db_path, llm=self.llm)
        self.store = self.graph.store
        self.rule_engine = self.graph.rule_engine
        self.playbook_rag = self.graph.playbook_rag

    def bind_checkpointer(self, saver: Any) -> None:
        self.graph.bind_checkpointer(saver)

    def handle_message(
        self,
        *,
        session_id: str,
        user_id: str,
        message: str,
        recipients: Optional[List[str]] = None,
        confirm_token: str = "",
    ) -> CRMResponse:
        state = self.graph.invoke_turn(
            session_id=session_id,
            user_id=user_id,
            message=message,
            recipients=recipients,
            confirm_token=confirm_token,
        )
        return CRMResponse(
            status=str(state.get("status") or "done"),
            intent=str(state.get("intent") or ""),
            public_reply=str(state.get("public_reply") or ""),
            session_id=session_id,
            customer_id=str(state.get("customer_id") or state.get("last_customer_id") or ""),
            quote_id=state.get("quote_id"),
            doc_id=str(state.get("doc_id") or ""),
            redacted_fields=list(state.get("redacted_fields") or []),
            audit_hash=str(state.get("audit_hash") or ""),
            rule_config_hash=str(state.get("rule_config_hash") or self.rule_engine.config_hash),
            trace_events=list(state.get("trace_events") or []),
        )
