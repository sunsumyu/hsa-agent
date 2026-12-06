"""
app/core/context/aligner_node_orchestrator.py
============================================
LangGraph `ALIGNER` 节点核心编排器：连接多轮指代消解、非取证直通、四层语义漏斗与分层路由。

执行流水线：
1. `_resolve_user_input`: 提取当轮真实提问并执行规则/LLM 指代消解，消除“上述/其中”歧义；
2. `handle_direct_turn`: 拦截闲聊、便签读取与工作底稿汇编轮次，置位 `synthesis_done` 直达 REPORTER；
3. `_run_semantic_alignment`: 驱动 `semantic_funnel` 完成医学术语->ICD-10->图谱侧载临时表对齐，
   并由 `classify_execution_plan` / `plan_execution_hybrid` 确定 L0/L1/L2 执行层级，同时重置单轮重试计数器。
"""

from typing import Any, Dict, List, Optional, Tuple
from loguru import logger
from langchain_core.runnables import RunnableConfig
from langchain_core.messages import HumanMessage
from domains.hsa.state.case_state import AuditState
from app.core.sql_evidence_resolver import resolve_user_query
from app.core.context.coreference_rewriter import coreference_rewriter
from app.core.context.direct_turn_dispatcher import handle_direct_turn
from domains.hsa.context.funnel import semantic_funnel
from domains.hsa.multi_agent.contracts import ExecutionTier
from domains.hsa.multi_agent.dynamic_supervisor import plan_execution_hybrid
from domains.hsa.multi_agent.tier_classifier import classify_execution_plan
from domains.hsa.skills.federated.fast_router import RouteType, fast_router


async def _resolve_user_input(
    state: AuditState,
    config: Optional[RunnableConfig],
) -> Optional[Tuple[str, str, List[Any]]]:
    """提取当轮用户输入并完成指代消解与轮次意图分类。

    先通过规则引擎 `coreference_rewriter.resolve_coreference` 展开“上述/其中”与嫌疑实体；
    若规则无法消解则触发有界 LLM 回退改写，返回 `(消解后命题, turn_type, key_entities)`。
    """
    raw_input = resolve_user_query(
        state,
        fallback_keys=["user_prompt", "user_query", "human_input", "question", "prompt", "query"],
    )
    if not raw_input:
        logger.warning("[AlignerNode] 未能从状态中提取到有效的用户提问，跳过对齐流")
        return None
    resolved_query, turn_type, key_entities = coreference_rewriter.resolve_coreference(raw_input, state)
    if coreference_rewriter.needs_llm_coreference_fallback(raw_input, resolved_query, turn_type, state):
        resolved_query = await coreference_rewriter.llm_fallback_rewrite(raw_input, state, config=config)
    logger.info(f"🧭 [AlignerNode] 当前轮次意图分类: {turn_type} | 命题消解: 「{resolved_query[:50]}...」")
    return resolved_query, turn_type, key_entities


async def _run_semantic_alignment(
    user_input: str,
    turn_type: str,
    metadata: Dict[str, Any],
    normalized_msgs: List[HumanMessage],
    config: Optional[RunnableConfig],
) -> Dict[str, Any]:
    """执行四层白盒语义漏斗映射、L0/L1/L2 调度定级，并构建单轮干净状态复位补丁。

    步骤：
    1. 运行 `semantic_funnel.execute_alignment_flow` 产出 ICD-10 与医院层级临时表；
    2. 通过 `classify_execution_plan` -> `fast_router` -> `plan_execution_hybrid` 确定执行层级与子任务计划；
    3. 重置 `raw_data`、`sql_query`、`sql_validated` 与各类 retry 计数器，防止上一轮残留污染本轮执行。
    """
    alignment_report = await semantic_funnel.execute_alignment_flow(user_input, config)
    metadata_update = {
        **metadata,
        "semantic_alignment": alignment_report,
        "user_question": user_input,
    }
    tier_plan = classify_execution_plan(user_input, metadata_update)
    if tier_plan.tier != ExecutionTier.L2_MULTI_AGENT and not metadata_update.get("fast_route_id"):
        route = fast_router.classify(user_input)
        if route.route_type != RouteType.UNKNOWN:
            metadata_update["fast_route_id"] = route.target_id
            tier_plan = classify_execution_plan(user_input, metadata_update)
        elif tier_plan.tier == ExecutionTier.L1_SOLO_SQL:
            tier_plan = await plan_execution_hybrid(user_input, metadata_update, config=config)
    metadata_update["execution_tier"] = tier_plan.tier.value
    metadata_update["execution_plan"] = tier_plan.model_dump(mode="json")
    temp_table = alignment_report.get("temp_table")
    logger.success(f"🎯 [AlignerNode] 语义白盒漏斗对齐成功，临时表: {temp_table}")
    return {
        "current_turn_query": user_input,
        "turn_type": turn_type,
        "metadata": metadata_update,
        "temp_table": temp_table,
        "schema_hint": alignment_report.get("explanation"),
        "messages": normalized_msgs,
        "raw_data": "",
        "sql_query": "",
        "sql_validated": False,
        "error_log": None,
        "retry_count": 0,
        "plan_retry_count": 0,
        "sql_retry_count": 0,
        "tool_step_count": 0,
    }


async def orchestrate_aligner_node(state: AuditState, config: Optional[RunnableConfig] = None) -> Dict[str, Any]:
    """前置白盒语义对齐、多轮指代消解、非取证直通与单轮状态清洗的深层编排器。

    分支逻辑：
    - 若命中 `handle_direct_turn`（如工作底稿汇编/闲聊），直接返回带 `synthesis_done` 的直通补丁；
    - 若上游已预设 `fast_route_id`，跳过耗时的语义漏斗并直接写入执行计划；
    - 否则执行完整的 `_run_semantic_alignment` 语义对齐流。
    """
    resolved = await _resolve_user_input(state, config)
    if resolved is None:
        return {}
    user_input, turn_type, key_entities = resolved

    metadata = {**(state.get("metadata") or {}), "user_question": user_input, "turn_type": turn_type}
    direct_result = handle_direct_turn(
        user_input=user_input,
        turn_type=turn_type,
        key_entities=key_entities,
        state=state,
        metadata=metadata,
    )
    if direct_result is not None:
        return direct_result

    from domains.hsa.infra.db_conn import is_clickhouse_in_cooldown
    if is_clickhouse_in_cooldown():
        safe_msg = "当前智能稽核服务暂时不可用，请稍后重试；如持续异常，请联系系统管理员。"
        logger.error("🛑 [Aligner Infra Circuit-Break] 底层数据引擎处于离线冷却窗口，跳过语义对齐与后续 LLM 调用。")
        return {
            "current_turn_query": user_input,
            "turn_type": turn_type,
            "metadata": {
                **metadata,
                "infra_error": True,
                "synthesis_done": True,
                "direct_response": safe_msg,
            },
            "error_log": safe_msg,
        }

    try:
        normalized_msgs = [HumanMessage(content=user_input)] if not state.get("messages") else []
        if metadata.get("fast_route_id"):
            tier_plan = classify_execution_plan(user_input, metadata)
            logger.success("⚡ [Aligner Bypass] 智能体命中直通分支，跳过语义对齐漏斗")
            return {
                "current_turn_query": user_input,
                "turn_type": turn_type,
                "metadata": {
                    **metadata,
                    "execution_tier": tier_plan.tier.value,
                    "execution_plan": tier_plan.model_dump(mode="json"),
                },
                "messages": normalized_msgs,
            }
        return await _run_semantic_alignment(user_input, turn_type, metadata, normalized_msgs, config)
    except Exception as e:
        logger.error(f"❌ [AlignerNode] 对齐流执行异常: {e}")
        return {}
