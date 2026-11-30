"""
app.multi_agent.dynamic_supervisor
==================================
Bounded hybrid dispatcher: keeps deterministic fast rules for routine queries,
and invokes a lightweight CoT-First LLM supervisor only on composite/nuanced audits.
"""

from __future__ import annotations

import json
import re
from typing import Any, Callable, Dict, List, Optional

from langchain_core.messages import HumanMessage, SystemMessage
from loguru import logger

from app.multi_agent.contracts import ExecutionTier, OrchestrationPlan, SubTaskSpec
from app.multi_agent.tier_classifier import classify_execution_plan

_SUPERVISOR_SYSTEM_PROMPT = """你是医保智能审计调度总控（DynamicSupervisor）。
请先在 <analysis> 中简要判断用户提问是否涉及多维度并发排查、图谱团伙关系或临床/政策豁免剔除，随后在 <plan> 中输出严格 JSON 调度契约。

可用专家白名单：
- GraphDetective：仅用于排查跨机构聚集、共享联系方式、欺诈团伙/窝案（requires_graph=true）
- SQLAuditor：用于单维度或多维度并发 ClickHouse 明细核算（subtasks 数组，最多 4 项）
- PolicyReviewer：用于医学合理性豁免筛选与医保法规对标复核（requires_policy_review=true）

输出格式（严格遵守先分析后结论顺序）：
<analysis>简要分析维度拆分与所需专家组合</analysis>
<plan>{"tier":"L1_SOLO_SQL 或 L2_MULTI_AGENT","requires_graph":false,"requires_policy_review":false,"reason":"一句话说明调度理由","subtasks":[{"subtask_id":"dim_1","focus_title":"子维度名称","query_instruction":"具体核算指令"}]}</plan>"""

_EXCLUSION_OR_NUANCE_KEYWORDS = (
    "排除",
    "剔除",
    "扣除",
    "特病",
    "急诊",
    "抢救",
    "肿瘤",
    "化疗",
    "放疗",
    "抱团",
    "串通",
    "同伙",
    "同一电话",
    "关联人",
)
_COMPOUND_SIGNALS = ("同时", "并且", "顺便", "以及", "分别", "合并排查", "连带", "还要", "再查")
_ENGLISH_LEAK_PREFIXES = (
    "let me analyze",
    "i need to",
    "planning:",
    "first, let's",
    "step 1:",
    "here is the",
    "to analyze this",
)
_MAX_SUBTASKS = 4


def has_english_draft_leakage(text: str) -> bool:
    """Detect English meta-planning leakage or missing Chinese content in model output."""
    cleaned = (text or "").strip()
    if not cleaned:
        return True
    lowered = cleaned.lower()
    if any(lowered.startswith(prefix) or f"\n{prefix}" in lowered for prefix in _ENGLISH_LEAK_PREFIXES):
        return True
    if len(cleaned) > 40:
        cjk_count = len(re.findall(r"[\u4e00-\u9fff]", cleaned))
        if cjk_count < 4:
            return True
    return False


def needs_dynamic_dispatch(
    query: str,
    rule_plan: OrchestrationPlan,
    metadata: Optional[Dict[str, Any]] = None,
) -> bool:
    """Decide whether a query bypassed static L2 keywords yet needs dynamic planning."""
    if rule_plan.tier != ExecutionTier.L1_SOLO_SQL:
        return False
    meta = metadata or {}
    if meta.get("fast_route_id") or meta.get("synthesis_done"):
        return False
    q = (query or "").strip()
    if not q:
        return False
    if any(kw in q for kw in _EXCLUSION_OR_NUANCE_KEYWORDS):
        return True
    return len(q) >= 18 and any(sig in q for sig in _COMPOUND_SIGNALS)


def _normalize_subtasks(raw_subtasks: Any, tier: ExecutionTier, fallback_query: str) -> List[SubTaskSpec]:
    items: List[SubTaskSpec] = []
    if isinstance(raw_subtasks, list):
        for idx, entry in enumerate(raw_subtasks[:_MAX_SUBTASKS]):
            if not isinstance(entry, dict):
                continue
            title = str(entry.get("focus_title") or f"专项核查 {idx + 1}").strip()
            inst = str(entry.get("query_instruction") or fallback_query).strip()
            sid = str(entry.get("subtask_id") or f"dim_{idx + 1}").strip() or f"dim_{idx + 1}"
            items.append(SubTaskSpec(subtask_id=sid, focus_title=title, query_instruction=inst))
    if tier == ExecutionTier.L2_MULTI_AGENT and not items:
        items.append(SubTaskSpec(subtask_id="primary_sql", focus_title="主维度数据核查", query_instruction=fallback_query))
    return items


def _parse_supervisor_plan(raw_text: str, fallback_query: str) -> Optional[OrchestrationPlan]:
    """Extract and validate CoT-First <plan> JSON from supervisor output."""
    if has_english_draft_leakage(raw_text):
        return None
    match = re.search(r"<plan>\s*(.*?)\s*</plan>", raw_text, re.DOTALL | re.IGNORECASE)
    if not match:
        return None
    payload_str = re.sub(r"^```(?:json)?\s*|\s*```$", "", match.group(1).strip(), flags=re.IGNORECASE)
    try:
        data = json.loads(payload_str)
    except Exception:
        return None
    if not isinstance(data, dict):
        return None
    tier_raw = str(data.get("tier") or "").strip()
    if tier_raw not in (ExecutionTier.L1_SOLO_SQL.value, ExecutionTier.L2_MULTI_AGENT.value):
        return None
    tier = ExecutionTier(tier_raw)
    subtasks = _normalize_subtasks(data.get("subtasks"), tier, fallback_query)
    return OrchestrationPlan(
        tier=tier,
        requires_graph=bool(data.get("requires_graph", False)) and tier == ExecutionTier.L2_MULTI_AGENT,
        requires_policy_review=bool(data.get("requires_policy_review", False)) and tier == ExecutionTier.L2_MULTI_AGENT,
        subtasks=subtasks,
        reason=str(data.get("reason") or "动态调度分类").strip()[:120],
        planner_source="llm_supervisor",
    )


class DynamicSupervisor:
    """Bounded LLM supervisor refining L1->L2 dispatch for compound audit intents."""

    def __init__(self, llm_caller: Optional[Callable[..., Any]] = None):
        self._llm_caller = llm_caller

    async def _call_llm(self, query: str, config: Any) -> Any:
        if self._llm_caller is not None:
            chat_fn = self._llm_caller
        else:
            from app.core.llm_provider import llm_provider
            chat_fn = llm_provider.chat
        messages = [
            SystemMessage(content=_SUPERVISOR_SYSTEM_PROMPT),
            HumanMessage(content=f"【审计问题】：{query}"),
        ]
        return await chat_fn(role="planner", messages=messages, config=config, max_tokens=1024)

    async def plan(
        self,
        query: str,
        rule_plan: OrchestrationPlan,
        config: Any = None,
    ) -> OrchestrationPlan:
        try:
            resp = await self._call_llm(query, config)
            raw_text = str(getattr(resp, "content", resp) or "")
            parsed = _parse_supervisor_plan(raw_text, query)
            if parsed is not None:
                return parsed
            logger.warning("[DynamicSupervisor] 输出未通过结构校验或存在草稿外溢，回退规则计划")
        except Exception as exc:
            logger.warning(f"[DynamicSupervisor] 动态调度异常，回退规则计划: {exc}")
        return rule_plan.model_copy(update={"planner_source": "fallback"})


dynamic_supervisor = DynamicSupervisor()


async def plan_execution_hybrid(
    query: str,
    metadata: Optional[Dict[str, Any]] = None,
    config: Any = None,
    supervisor: Optional[DynamicSupervisor] = None,
) -> OrchestrationPlan:
    """Rule-first hybrid planner: runs DynamicSupervisor only on ambiguous/compound intents."""
    rule_plan = classify_execution_plan(query, metadata)
    if not needs_dynamic_dispatch(query, rule_plan, metadata):
        return rule_plan
    return await (supervisor or dynamic_supervisor).plan(query, rule_plan, config=config)
