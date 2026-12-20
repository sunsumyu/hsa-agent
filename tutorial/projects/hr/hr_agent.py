"""人力资源（HR）完整独立 Agent（基于 Argus 通用底座，独立零耦合）。

覆盖完整 6 层生产级闭环：
  L1 HR 会话隔离 + LangGraph MemorySaver Checkpointer
  L2 LangGraph StateGraph（继承 cores.base.BaseCognitiveState）+ 结构化 HR 规划器
  L3 版本化员工手册 BM25 检索（[CITE:HR-xxx@2026-v1]）+ 客观技能匹配打分
  L4 YAML 规则引擎（cores.base.BaseRuleEngine + SHA-256 config_hash）+ 符号门禁（反歧视 / 版本门禁 / PII 脱敏）
  L5 SHA-256 防篡改审计链
  L6 Argus EgressGate 分级 SSE 出口
"""

from __future__ import annotations

import importlib.util
import json
import os
import sys
import urllib.request
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional, Protocol, Set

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


hr_graph_mod = _load("hr_graph_mod", "hr_graph.py")

verify_hr_audit = hr_graph_mod.verify_hr_audit


class HRLLMPort(Protocol):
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
                        {"role": "system", "content": "你是 HR 助手，禁止基于年龄/性别/婚育/民族做筛选建议，禁止泄露个人隐私。"},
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


def _load_optional_llm() -> Optional[HRLLMPort]:
    k = (os.getenv("HR_LLM_API_KEY") or "").strip()
    u = (os.getenv("HR_LLM_BASE_URL") or "").strip()
    m = (os.getenv("HR_LLM_MODEL") or "").strip()
    return _EnvOpenAIAdapter(u, k, m) if (k and u and m) else None


def classify_hr_intent(message: str, has_candidate: bool) -> str:
    return hr_graph_mod.classify_hr_intent_deterministic(message, has_candidate)


@dataclass
class HRResponse:
    status: str
    intent: str
    public_reply: str
    session_id: str
    score: int = 0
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
            "score": self.score,
            "doc_id": self.doc_id,
            "redacted_fields": list(self.redacted_fields),
            "audit_hash": self.audit_hash,
            "rule_config_hash": self.rule_config_hash,
        }


class HRAgent:
    def __init__(self, db_path: Path | str, *, llm: Optional[HRLLMPort] = None) -> None:
        self.db_path = Path(db_path)
        self.llm = llm if llm is not None else _load_optional_llm()
        self.graph = hr_graph_mod.HRGraph(self.db_path, llm=self.llm)
        self.rule_engine = self.graph.rule_engine
        self.handbook_rag = self.graph.handbook_rag

    def bind_checkpointer(self, saver: Any) -> None:
        self.graph.bind_checkpointer(saver)

    def handle_message(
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
    ) -> HRResponse:
        state = self.graph.invoke_turn(
            session_id=session_id,
            user_id=user_id,
            message=message,
            policy_version=policy_version,
            candidate_name=candidate_name,
            candidate_skills=candidate_skills,
            required_skills=required_skills,
            note=note,
        )
        return HRResponse(
            status=str(state.get("status") or "done"),
            intent=str(state.get("intent") or ""),
            public_reply=str(state.get("public_reply") or ""),
            session_id=session_id,
            score=int(state.get("score") or 0),
            doc_id=str(state.get("doc_id") or ""),
            redacted_fields=list(state.get("redacted_fields") or []),
            audit_hash=str(state.get("audit_hash") or ""),
            rule_config_hash=str(state.get("rule_config_hash") or self.rule_engine.config_hash),
            trace_events=list(state.get("trace_events") or []),
        )
