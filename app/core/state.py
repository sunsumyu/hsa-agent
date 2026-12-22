"""
app.core.state — 分层状态定义
===============================
将 LangGraph State 拆分为三层:
  1. WorkflowState   — 框架通用 (messages, retry, error)
  2. TaskArtifacts    — 任务中间态 (query, raw_data, report)
  3. AuditDomainContext — 领域专属 (methodology, audit_findings)

组合为最终的 AuditState 供 agent_graph 使用,
同时保持各层可独立测试和复用。
"""

from __future__ import annotations

import operator
from typing import (
    Annotated,
    Any,
    Dict,
    List,
    Optional,
    Sequence,
    TypedDict,
)

from langchain_core.messages import BaseMessage
from pydantic import BaseModel, Field


# ── 辅助 Reducer 函数 ─────────────────────────────────────────

def _default_message_reducer(left: List, right: List) -> List:
    """[V90.4] 企业级消息合并：委托给 message_sanitizer 的去重+压缩+净化 pipeline。"""
    from app.core.memory.message_sanitizer import trim_and_sanitize
    return trim_and_sanitize(left, right, max_total=40, keep_head=5, keep_tail=25)


def _merge_dict(left: Dict, right: Dict) -> Dict:
    """字典浅合并 reducer：保留 left 旧键并以 right 新键增量覆写，防止节点局部更新抹除 metadata。"""
    new = (left or {}).copy()
    new.update(right or {})
    return new


def _merge_list(left: List, right: List) -> List:
    """列表追加合并 reducer，用于 messages 等需要全量保留的字段。"""
    return (left or []) + (right or [])


def _overwrite_list(left: List, right: List) -> List:
    """列表覆盖 reducer，用于 sql_history 等由 coder_agent 内部维护全量的字段。

    如果 right 非空，直接用 right 覆盖 left（coder_agent 内部已累加全量）。
    如果 right 为空，保留 left（避免循环间覆盖丢失）。
    """
    if right is not None and len(right) > 0:
        return right
    return left or []


def _merge_citations(left: List, right: List) -> List:
    """合并并按 citation_id 去重当前轮次检索到的溯源账本。"""
    from app.core.rag.citation_ledger import merge_citation_ledgers
    return merge_citation_ledgers(left, right)


# ── Layer 1: 框架通用状态 ──────────────────────────────────────

class WorkflowState(TypedDict, total=False):
    """Layer 1 框架通用状态：控制消息流转（带去重压缩 reducer）、重试计数、错误日志与 HITL 挂起标志。"""
    messages: Annotated[Sequence[BaseMessage], _default_message_reducer]
    session_id: str
    retry_count: int
    plan_retry_count: int
    sql_retry_count: int
    tool_step_count: int
    error_log: Optional[str]
    human_input: Optional[str]
    is_awaiting_human: bool
    loop_count: int
    next_step: str


# ── Layer 2: 任务中间态 ────────────────────────────────────────

class TaskArtifacts(TypedDict, total=False):
    """Layer 2 任务中间态：存储拆解任务、SQL 文本与历史、原始结果集、校验标志、追踪链及去重引文台账。"""
    tasks: List[str]
    sql_query: str
    sql_history: Annotated[List[str], _overwrite_list]
    raw_data: str
    evidence_row_count: int  # [证据对账] 证据通道中实际可解析的行数（与 raw_data Append-Only 同步累加）
    structured_totals: Optional[Dict[str, Any]]  # [结构化数据平面] 确定性对账总笔数与总金额
    sql_validated: bool
    execution_trace: List[str]
    schema_hint: Optional[str]
    metadata: Annotated[Dict[str, Any], _merge_dict]
    retrieved_citations: Annotated[List[Dict[str, Any]], _merge_citations]


# ── 状态生命周期与清洗标准化导出 (Matt Pocock Deep Module) ─────────
from app.core.state_governance import (
    build_initial_audit_state,
    create_turn_reset_patch,
    filter_state_for_logging,
)

