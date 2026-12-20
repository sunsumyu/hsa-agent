"""采购与供应链完整独立 Agent（基于 Argus 通用底座，独立零耦合）。"""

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


proc_rules = _load("proc_service_mvp", "procurement_service.py")
proc_graph_mod = _load("proc_graph_mod", "proc_graph.py")

verify_proc_audit = proc_graph_mod.verify_proc_audit


class ProcLLMPort(Protocol):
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
                        {"role": "system", "content": "你是采购助手，不得泄露其他供应商报价或内部目标价。"},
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


def _load_optional_llm() -> Optional[ProcLLMPort]:
    k = (os.getenv("PROC_LLM_API_KEY") or "").strip()
    u = (os.getenv("PROC_LLM_BASE_URL") or "").strip()
    m = (os.getenv("PROC_LLM_MODEL") or "").strip()
    return _EnvOpenAIAdapter(u, k, m) if (k and u and m) else None


@dataclass
class ProcResponse:
    status: str
    public_reply: str
    session_id: str
    po_id: Optional[int] = None
    total_cents: int = 0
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
            "po_id": self.po_id,
            "total_cents": self.total_cents,
            "doc_id": self.doc_id,
            "redacted_fields": list(self.redacted_fields),
            "audit_hash": self.audit_hash,
            "rule_config_hash": self.rule_config_hash,
        }


class ProcurementAgent:
    def __init__(self, db_path: Path | str, *, llm: Optional[ProcLLMPort] = None) -> None:
        self.db_path = Path(db_path)
        self.llm = llm if llm is not None else _load_optional_llm()
        self.graph = proc_graph_mod.ProcurementGraph(self.db_path, llm=self.llm)
        self.rule_engine = self.graph.rule_engine
        self.policy_rag = self.graph.policy_rag

    def bind_checkpointer(self, saver: Any) -> None:
        self.graph.bind_checkpointer(saver)

    def issue_token(self, vendor_id: str, qty: int, unit_price_cents: int) -> str:
        return self.graph.issue_token(vendor_id, qty, unit_price_cents)

    def ask_policy(self, *, session_id: str, user_id: str, message: str) -> ProcResponse:
        state = self.graph.invoke_turn(
            {
                "thread_id": session_id,
                "messages": [],
                "metadata": {"domain": "procurement", "user_id": user_id},
                "current_step": "START",
                "error_log": None,
                "retry_count": 0,
                "is_awaiting_human": False,
                "user_id": user_id,
                "user_message": message,
                "mode": "policy_qa",
                "vendor_id": "",
                "vendor_name": "",
                "qty": 0,
                "unit_price_cents": 0,
                "status": "done",
                "trace_events": [],
            }
        )
        return self._to_response(session_id, state)

    def submit_purchase_order(
        self,
        *,
        session_id: str,
        user_id: str,
        vendor: proc_rules.VendorProfile,
        qty: int,
        unit_price_cents: int,
        tax_rate: float = 0.0,
        freight_cents: int = 0,
        gr_qty: Optional[int] = None,
        invoice_qty: Optional[int] = None,
        invoice_total_cents: Optional[int] = None,
        competitor_quotes: Optional[Dict[str, int]] = None,
        confirm_token: str = "",
    ) -> ProcResponse:
        state = self.graph.invoke_turn(
            {
                "thread_id": session_id,
                "messages": [],
                "metadata": {"domain": "procurement", "user_id": user_id},
                "current_step": "START",
                "error_log": None,
                "retry_count": 0,
                "is_awaiting_human": False,
                "user_id": user_id,
                "user_message": f"PO {vendor.vendor_id} qty={qty} unit={unit_price_cents}",
                "mode": "purchase_order",
                "vendor_id": vendor.vendor_id,
                "vendor_name": vendor.name,
                "vendor_approved": vendor.approved,
                "vendor_blacklisted": vendor.blacklisted,
                "qty": qty,
                "unit_price_cents": unit_price_cents,
                "tax_rate": tax_rate,
                "freight_cents": freight_cents,
                "gr_qty": gr_qty,
                "invoice_qty": invoice_qty,
                "invoice_total_cents": invoice_total_cents,
                "competitor_quotes": competitor_quotes,
                "confirm_token": confirm_token,
                "status": "done",
                "trace_events": [],
            }
        )
        return self._to_response(session_id, state)

    def _to_response(self, session_id: str, state: Dict[str, Any]) -> ProcResponse:
        return ProcResponse(
            status=str(state.get("status") or "done"),
            public_reply=str(state.get("public_reply") or ""),
            session_id=session_id,
            po_id=state.get("po_id"),
            total_cents=int(state.get("total_cents") or 0),
            doc_id=str(state.get("doc_id") or ""),
            redacted_fields=list(state.get("redacted_fields") or []),
            audit_hash=str(state.get("audit_hash") or ""),
            rule_config_hash=str(state.get("rule_config_hash") or self.rule_engine.config_hash),
            trace_events=list(state.get("trace_events") or []),
        )
