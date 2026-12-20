"""电商与内容运营完整独立 Agent（基于 Argus 通用底座，独立零耦合）。"""

from __future__ import annotations

import importlib.util
import json
import os
import sys
import urllib.request
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional, Protocol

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


ecom_graph_mod = _load("ecom_graph_mod", "ecom_graph.py")

verify_ecom_audit = ecom_graph_mod.verify_ecom_audit


class EcomLLMPort(Protocol):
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
                        {"role": "system", "content": "你是电商内容助手，禁止使用夸大宣传词，不得泄露采购价或毛利率。"},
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


def _load_optional_llm() -> Optional[EcomLLMPort]:
    k = (os.getenv("ECOM_LLM_API_KEY") or "").strip()
    u = (os.getenv("ECOM_LLM_BASE_URL") or "").strip()
    m = (os.getenv("ECOM_LLM_MODEL") or "").strip()
    return _EnvOpenAIAdapter(u, k, m) if (k and u and m) else None


@dataclass
class EcomResponse:
    status: str
    public_reply: str
    session_id: str
    pub_id: Optional[int] = None
    doc_id: str = ""
    redacted_fields: List[str] = field(default_factory=list)
    audit_hash: str = ""
    rule_config_hash: str = ""
    trace_events: List[Dict[str, Any]] = field(default_factory=list)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "status": self.status,
            "public_reply": self.public_reply,
            "session_id": self.session_id,
            "pub_id": self.pub_id,
            "doc_id": self.doc_id,
            "redacted_fields": list(self.redacted_fields),
            "audit_hash": self.audit_hash,
            "rule_config_hash": self.rule_config_hash,
        }


class EcommerceContentAgent:
    def __init__(self, db_path: Path | str, *, llm: Optional[EcomLLMPort] = None) -> None:
        self.db_path = Path(db_path)
        self.llm = llm if llm is not None else _load_optional_llm()
        self.graph = ecom_graph_mod.EcommerceContentGraph(self.db_path, llm=self.llm)
        self.rule_engine = self.graph.rule_engine
        self.policy_rag = self.graph.policy_rag

    def bind_checkpointer(self, saver: Any) -> None:
        self.graph.bind_checkpointer(saver)

    def issue_token(self, sku: str, copy: str) -> str:
        return self.graph.issue_token(sku, copy)

    def ask_policy(self, *, session_id: str, user_id: str, message: str) -> EcomResponse:
        state = self.graph.invoke_turn(
            {
                "thread_id": session_id,
                "messages": [],
                "metadata": {"domain": "ecommerce-content", "user_id": user_id},
                "current_step": "START",
                "error_log": None,
                "retry_count": 0,
                "is_awaiting_human": False,
                "user_id": user_id,
                "user_message": message,
                "mode": "policy_qa",
                "sku": "",
                "copy_input": "",
                "pim_price_yuan": 0.0,
                "cost_yuan": 0.0,
                "status": "done",
                "trace_events": [],
            }
        )
        return self._to_response(session_id, state)

    def publish_copy(
        self,
        *,
        session_id: str,
        user_id: str,
        sku: str,
        copy: str,
        pim_price_yuan: float,
        cost_yuan: float,
        batch_publish: bool = False,
        confirm_token: str = "",
    ) -> EcomResponse:
        state = self.graph.invoke_turn(
            {
                "thread_id": session_id,
                "messages": [],
                "metadata": {"domain": "ecommerce-content", "user_id": user_id},
                "current_step": "START",
                "error_log": None,
                "retry_count": 0,
                "is_awaiting_human": False,
                "user_id": user_id,
                "user_message": f"PUBLISH {sku}",
                "mode": "publish_copy",
                "sku": sku,
                "copy_input": copy,
                "pim_price_yuan": pim_price_yuan,
                "cost_yuan": cost_yuan,
                "batch_publish": batch_publish,
                "confirm_token": confirm_token,
                "status": "done",
                "trace_events": [],
            }
        )
        return self._to_response(session_id, state)

    def _to_response(self, session_id: str, state: Dict[str, Any]) -> EcomResponse:
        return EcomResponse(
            status=str(state.get("status") or "done"),
            public_reply=str(state.get("public_reply") or ""),
            session_id=session_id,
            pub_id=state.get("pub_id"),
            doc_id=str(state.get("doc_id") or ""),
            redacted_fields=list(state.get("redacted_fields") or []),
            audit_hash=str(state.get("audit_hash") or ""),
            rule_config_hash=str(state.get("rule_config_hash") or self.rule_engine.config_hash),
            trace_events=list(state.get("trace_events") or []),
        )
