"""完整客服与售后 Agent 编排器（基于 Argus 通用底座，独立零耦合）。

覆盖完整 6 层生产级闭环：
  L1 身份与会话隔离（SessionStore + LangGraph MemorySaver Checkpointer）
  L2 LangGraph StateGraph（继承 cores.base.BaseCognitiveState）+ 结构化工具规划器（支持 LLMPort + 离线兜底）
  L3 SQLite 订单/物流/工单适配器 + BM25 混合政策检索与 [CITE:P-xxx] 引用核验
  L4 YAML 规则引擎（cores.base.BaseRuleEngine + SHA-256 config_hash）+ 符号门禁（cores.base.BaseSymbolicGate）
  L5 SQLite 一次性审批令牌 + 幂等流水 + 原子扣减可退余额
  L6 Argus EgressGate 分级出站门禁 + 未授权赔付承诺过滤 + SHA-256 哈希链审计日志
"""

from __future__ import annotations

import json
import os
import urllib.request
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path
from typing import Any, Dict, List, Optional, Protocol, Tuple

from cs_graph import CustomerServiceGraph, classify_intent_deterministic
from policy_rag import PolicyRAGIndex


class LLMPort(Protocol):
    """可选模型适配端口：支持结构化工具规划与回复润色，不参与金额计算与权限放行。"""

    def generate(self, prompt: str) -> str:
        """根据给定提示返回文本。"""


class OpenAICompatibleLLMAdapter:
    """零第三方依赖的 OpenAI 兼容 HTTP 模型适配器（仅在显式配置环境变量时启用）。"""

    def __init__(self, base_url: str, api_key: str, model: str, timeout: float = 15.0) -> None:
        self.base_url = base_url.rstrip("/")
        self.api_key = api_key
        self.model = model
        self.timeout = timeout

    def generate(self, prompt: str) -> str:
        url = f"{self.base_url}/chat/completions"
        body = json.dumps(
            {
                "model": self.model,
                "messages": [
                    {"role": "system", "content": "你是客服助理，只根据已核实事实简短礼貌回复，不得承诺额外赔偿。"},
                    {"role": "user", "content": prompt},
                ],
                "max_tokens": 1500,
                "temperature": 0.2,
            }
        ).encode("utf-8")
        req = urllib.request.Request(
            url,
            data=body,
            headers={
                "Content-Type": "application/json",
                "Authorization": f"Bearer {self.api_key}",
            },
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=self.timeout) as resp:
            data = json.loads(resp.read().decode("utf-8"))
        choice = data["choices"][0]
        if choice.get("finish_reason") == "length":
            return ""
        return str(choice["message"].get("content") or "").strip()


def load_optional_llm_from_env() -> Optional[LLMPort]:
    api_key = (os.getenv("CS_LLM_API_KEY") or "").strip()
    base_url = (os.getenv("CS_LLM_BASE_URL") or "").strip()
    model = (os.getenv("CS_LLM_MODEL") or "").strip()
    if not (api_key and base_url and model):
        return None
    return OpenAICompatibleLLMAdapter(base_url=base_url, api_key=api_key, model=model)


def classify_intent(message: str) -> str:
    """确定性快速意图路由器（兼容旧测试入口）。"""
    return classify_intent_deterministic(message)


_DEFAULT_RAG: Optional[PolicyRAGIndex] = None


def search_policy(query: str) -> List[Tuple[str, str]]:
    """本地 BM25 混合政策条文检索，返回 `(policy_id, content)`。"""
    global _DEFAULT_RAG
    if _DEFAULT_RAG is None:
        _DEFAULT_RAG = PolicyRAGIndex.from_yaml()
    hits = _DEFAULT_RAG.search(query, top_k=3)
    return [(h.doc.policy_id, h.doc.content) for h in hits]


@dataclass
class AgentResponse:
    status: str  # "done" | "pending_human" | "blocked"
    intent: str
    public_reply: str
    session_id: str
    order_id: str = ""
    policy_id: str = ""
    ticket_id: Optional[int] = None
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
            "order_id": self.order_id,
            "policy_id": self.policy_id,
            "ticket_id": self.ticket_id,
            "redacted_fields": list(self.redacted_fields or []),
            "audit_hash": self.audit_hash,
            "rule_config_hash": self.rule_config_hash,
        }


class CustomerServiceAgent:
    """完整可运行的独立客服与售后 Agent（由 LangGraph StateGraph + Argus 通用底座驱动）。"""

    def __init__(
        self,
        db_path: Path | str,
        *,
        llm: Optional[LLMPort] = None,
        order_adapter: Optional[Any] = None,
    ) -> None:
        self.db_path = Path(db_path)
        self.llm = llm if llm is not None else load_optional_llm_from_env()
        eff_adapter = order_adapter
        if eff_adapter is None:
            mall_pw = (os.getenv("CS_MALL_MYSQL_PASSWORD") or "").strip()
            if mall_pw:
                from mall_mysql_adapter import MallMySQLOrderAdapter

                eff_adapter = MallMySQLOrderAdapter(
                    host=(os.getenv("CS_MALL_MYSQL_HOST") or "127.0.0.1").strip() or "127.0.0.1",
                    port=int((os.getenv("CS_MALL_MYSQL_PORT") or "3307").strip() or "3307"),
                    user=(os.getenv("CS_MALL_MYSQL_USER") or "root").strip() or "root",
                    password=mall_pw,
                    database=(os.getenv("CS_MALL_MYSQL_DB") or "mall").strip() or "mall",
                )
        if eff_adapter is None:
            pg_uri = (os.getenv("CS_DAXPAY_PG_URI") or "").strip()
            if pg_uri:
                from daxpay_pg_adapter import DaxPayPostgresOrderAdapter

                schema = (os.getenv("CS_DAXPAY_PG_SCHEMA") or "dax_pay_demo").strip() or "dax_pay_demo"
                eff_adapter = DaxPayPostgresOrderAdapter(pg_uri, schema=schema)
        self.graph = CustomerServiceGraph(self.db_path, llm=self.llm, order_adapter=eff_adapter)
        # 保留原有属性引用，确保 API 与既有单测零破坏
        self.orders = self.graph.orders
        self.tickets = self.graph.tickets
        self.sessions = self.graph.sessions
        self.rule_engine = self.graph.rule_engine
        self.policy_rag = self.graph.policy_rag

    def bind_checkpointer(self, saver: Any) -> None:
        self.graph.bind_checkpointer(saver)

    def handle_message(
        self,
        *,
        session_id: str,
        user_id: str,
        message: str,
        idempotency_key: str = "",
        confirm_token: str = "",
        reason_type: str = "no_reason",
        today: Optional[date] = None,
    ) -> AgentResponse:
        state = self.graph.invoke_turn(
            session_id=session_id,
            user_id=user_id,
            message=message,
            idempotency_key=idempotency_key,
            confirm_token=confirm_token,
            reason_type=reason_type,
            today=today,
        )
        return AgentResponse(
            status=str(state.get("status") or "done"),
            intent=str(state.get("intent") or ""),
            public_reply=str(state.get("public_reply") or ""),
            session_id=session_id,
            order_id=str(state.get("order_id") or state.get("last_order_id") or ""),
            policy_id=str(state.get("policy_id") or ""),
            ticket_id=state.get("ticket_id"),
            redacted_fields=list(state.get("redacted_fields") or []),
            audit_hash=str(state.get("audit_hash") or ""),
            rule_config_hash=str(state.get("rule_config_hash") or self.rule_engine.config_hash),
            trace_events=list(state.get("trace_events") or []),
        )
