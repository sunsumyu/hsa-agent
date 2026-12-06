"""
domains.hsa.multi_agent.dynamic_supervisor
==================================
Bounded hybrid dispatcher: keeps deterministic fast rules for routine queries,
and invokes a lightweight CoT-First LLM supervisor only on composite/nuanced audits.
"""

from __future__ import annotations

import os
from typing import Any, Callable, Dict, List, Optional

from langchain_core.messages import HumanMessage, SystemMessage
from loguru import logger
from pydantic import BaseModel, Field

from app.core.protocol.structured_output_guard import (
    StructuredOutputGuard,
    StructuredOutputPolicy,
    extract_json_snippet,
    has_english_draft_leakage,
    parse_json_resilient,
    structured_output_guard,
)
from domains.hsa.multi_agent.contracts import ExecutionTier, OrchestrationPlan, SubTaskSpec
from domains.hsa.multi_agent.tier_classifier import classify_execution_plan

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
_MAX_SUBTASKS = 4


class _SupervisorPlanPayload(BaseModel):
    """Internal Pydantic validation schema for LLM supervisor <plan> JSON."""

    tier: ExecutionTier
    requires_graph: bool = False
    requires_policy_review: bool = False
    reason: str = "动态调度分类"
    subtasks: List[SubTaskSpec] = Field(default_factory=list)


def needs_dynamic_dispatch(
    query: str,
    rule_plan: OrchestrationPlan,
    metadata: Optional[Dict[str, Any]] = None,
) -> bool:
    """判断看似简单的 L1 提问是否隐含复合维度或排除语义，从而需要唤醒 LLM 动态调度器。

    仅当静态规则分类为 `L1_SOLO_SQL`、未命中快路/直通标记，且问题命中排除/特病/串通关键词，
    或长句包含“同时/并且/分别”等复合信号时返回 True。
    """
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
    """清洗并规整 LLM 输出的 subtasks 列表，截断至最多 `_MAX_SUBTASKS` 项，L2 空列表自动补齐主维度。"""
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


def _normalize_supervisor_dict(data: Dict[str, Any], fallback_query: str) -> Dict[str, Any]:
    """标准化调度器 JSON 字典，确保非 L2 层级强行关闭图谱与政策复核开关并校验字段长度。"""
    tier_raw = str(data.get("tier") or "").strip()
    is_l2 = tier_raw == ExecutionTier.L2_MULTI_AGENT.value
    tier_enum = ExecutionTier(tier_raw) if tier_raw in (ExecutionTier.L1_SOLO_SQL.value, ExecutionTier.L2_MULTI_AGENT.value) else None
    subtasks = _normalize_subtasks(data.get("subtasks"), tier_enum or ExecutionTier.L1_SOLO_SQL, fallback_query)
    return {
        "tier": tier_raw,
        "requires_graph": bool(data.get("requires_graph", False)) and is_l2,
        "requires_policy_review": bool(data.get("requires_policy_review", False)) and is_l2,
        "reason": str(data.get("reason") or "动态调度分类").strip()[:120] or "动态调度分类",
        "subtasks": [st.model_dump() for st in subtasks],
    }


def _to_orchestration_plan(payload: _SupervisorPlanPayload) -> OrchestrationPlan:
    """将校验后的内部契约 `_SupervisorPlanPayload` 转换为对外 `OrchestrationPlan`（标记来源为 llm_supervisor）。"""
    return OrchestrationPlan(
        tier=payload.tier,
        requires_graph=payload.requires_graph and payload.tier == ExecutionTier.L2_MULTI_AGENT,
        requires_policy_review=payload.requires_policy_review and payload.tier == ExecutionTier.L2_MULTI_AGENT,
        subtasks=payload.subtasks,
        reason=payload.reason,
        planner_source="llm_supervisor",
    )


def _parse_supervisor_plan(raw_text: str, fallback_query: str) -> Optional[OrchestrationPlan]:
    """从 CoT-First 调度输出中提取 `<plan>` JSON，拦截英文思考草稿外溢并执行容错解析。"""
    if has_english_draft_leakage(raw_text):
        return None
    snippet = extract_json_snippet(raw_text, tag_name="plan")
    if not snippet:
        return None
    data, _, _ = parse_json_resilient(snippet, allow_json_repair=True)
    if data is None:
        return None
    try:
        payload = _SupervisorPlanPayload.model_validate(_normalize_supervisor_dict(data, fallback_query))
        return _to_orchestration_plan(payload)
    except Exception as exc:
        logger.debug(f"[DynamicSupervisor] <plan> payload validation failed: {exc}")
        return None


def _resolve_default_repair_retries() -> int:
    raw = os.getenv("SUPERVISOR_MAX_REPAIR_RETRIES", "1").strip()
    try:
        return max(0, min(2, int(raw)))
    except ValueError:
        return 1


class DynamicSupervisor:
    """有界 LLM 动态调度总控：对复合型/含豁免条件的审计需求进行精准子任务拆解与专家编排。"""

    def __init__(
        self,
        llm_caller: Optional[Callable[..., Any]] = None,
        max_repair_retries: Optional[int] = None,
        guard: Optional[StructuredOutputGuard] = None,
    ):
        """初始化调度器，支持注入自定义 LLM 调用器、最大修复次数与 StructuredOutputGuard。"""
        self._llm_caller = llm_caller
        self._max_repair_retries = (
            _resolve_default_repair_retries() if max_repair_retries is None else max(0, min(2, max_repair_retries))
        )
        self._guard = guard or structured_output_guard

    async def _call_llm(self, query: str, config: Any, messages_override: Optional[List[Any]] = None) -> Any:
        """调用 `planner` 角色模型生成 `<analysis>` + `<plan>` CoT-First 调度响应。"""
        if self._llm_caller is not None:
            chat_fn = self._llm_caller
        else:
            from app.core.llm_provider import llm_provider

            chat_fn = llm_provider.chat
        messages = messages_override or [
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
        """执行有界动态调度规划：经 StructuredOutputGuard 解析与最多 N 次修复重试，失败则安全回退规则计划。"""
        try:
            resp = await self._call_llm(query, config)
            raw_text = str(getattr(resp, "content", resp) or "")
            policy = StructuredOutputPolicy(
                tag_name="plan",
                max_repair_retries=self._max_repair_retries,
                allow_json_repair=True,
                reject_english_draft_leak=True,
            )

            async def _repair_caller(repair_prompt: str) -> Any:
                msgs = [
                    SystemMessage(content=_SUPERVISOR_SYSTEM_PROMPT),
                    HumanMessage(content=f"【审计问题】：{query}\n\n{repair_prompt}"),
                ]
                return await self._call_llm(query, config, messages_override=msgs)

            result = await self._guard.parse_or_repair(
                raw_text=raw_text,
                schema_cls=_SupervisorPlanPayload,
                policy=policy,
                repair_caller=_repair_caller if self._max_repair_retries > 0 else None,
                normalizer=lambda d: _normalize_supervisor_dict(d, query),
            )
            if result.value is not None and result.source != "fallback":
                return _to_orchestration_plan(result.value)
            logger.warning(f"[DynamicSupervisor] 输出未通过结构校验，回退规则计划: {result.validation_errors}")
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
    """规则优先的混合调度入口：常规问题零成本直走静态分类，仅疑难/复合问题唤醒 DynamicSupervisor。"""
    rule_plan = classify_execution_plan(query, metadata)
    if not needs_dynamic_dispatch(query, rule_plan, metadata):
        return rule_plan
    return await (supervisor or dynamic_supervisor).plan(query, rule_plan, config=config)
