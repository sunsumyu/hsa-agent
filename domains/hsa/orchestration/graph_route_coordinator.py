"""
app/orchestration/graph_route_coordinator.py
============================================
LangGraph 主图条件边（Conditional Edges）统一路由协调器。

核心职责：
1. 集中管理 ALIGNER / PLANNER / SQLEXEC / CRITIC 四处节点出口的分支决策；
2. 实施刚性防死循环熔断（MAX_RETRIES=1，MAX_TOOL_STEPS=5），避免生产环境多轮乒乓；
3. 根据错误语义区分「意图/方法论偏差（回流 PLANNER）」与「SQL/执行偏差（回流 SQLEXEC）」。
"""

from typing import Optional
from loguru import logger
from langchain_core.messages import ToolMessage
from domains.hsa.state.case_state import AuditState
from app.core.context.gates import QualityGate
from app.core.config import settings

# [Matt Pocock 刚性熔断接缝] 生产交互单轮微调最多 1 次，严禁多轮乒乓死循环
MAX_RETRIES = min(settings.max_agent_retries, 1)
# 单次 SQLEXEC 阶段最大工具调用步数，防止 ReAct 复读机死循环
MAX_TOOL_STEPS = 5


def route_aligner_post(state: AuditState) -> str:
    """ALIGNER 节点后的条件路由决策器。

    路由优先级：
    1. 命中 `metadata["synthesis_done"]`（闲聊、便签、底稿直通）-> 直达 `REPORTER`；
    2. 识别为 `execution_tier == "L2_MULTI_AGENT"` -> 进入 `MULTI_AGENT_HUB` 异构协同；
    3. 其余常规或快路请求 -> 进入 `PLANNER`。
    """
    metadata = state.get("metadata") or {}
    if metadata.get("synthesis_done"):
        logger.info("⚡ [Graph Route] ALIGNER 命中直通分流，跳过 PLANNER/CONSOLIDATOR 直达 REPORTER。")
        return "REPORTER"
    if metadata.get("execution_tier") == "L2_MULTI_AGENT":
        logger.info("🕸️ [Graph Route] ALIGNER 识别为 L2 异构多专家任务，路由至 MULTI_AGENT_HUB。")
        return "MULTI_AGENT_HUB"
    return "PLANNER"


def route_planner_post(state: AuditState, max_retries: int = MAX_RETRIES) -> str:
    """PLANNER 节点后的条件路由决策器。

    路由规则：
    1. `synthesis_done` 直通标记 -> `CONSOLIDATOR`；
    2. 存在 `error_log`（Gate 1 意图校验未通过）：
       - 若 `plan_retry_count` 或 `retry_count` 超过 `max_retries`，熔断直通 `CONSOLIDATOR` 降级；
       - 否则走向 `CRITIC` 诊断纠偏；
    3. 规划正常 -> 进入 `SQLEXEC`。
    """
    metadata = state.get("metadata") or {}
    if metadata.get("synthesis_done"):
        return "CONSOLIDATOR"
    if state.get("error_log"):
        if state.get("plan_retry_count", 0) > max_retries or state.get("retry_count", 0) > max_retries:
            logger.warning("🛑 [Graph Route] PLANNER 规划重试已达上限，熔断直通 CONSOLIDATOR 降级汇总。")
            return "CONSOLIDATOR"
        logger.info("🔄 [Graph Route] Gate 1 意图校验失败，走向 CRITIC 自愈。")
        return "CRITIC"
    return "SQLEXEC"


def route_critic_post(state: AuditState, max_retries: int = MAX_RETRIES) -> str:
    """CRITIC 节点后的条件路由决策器：精准分离意图回流与执行回流。

    路由规则：
    1. 识别错误文本包含方法论/意图/Gate 1/RANKING 语义偏差：
       - 超 `max_retries` 熔断 -> `CONSOLIDATOR`；未超限 -> 回流 `PLANNER` 重规划；
    2. 否则视为 SQL 语法、字段或执行结果偏差：
       - 超 `max_retries` 熔断 -> `CONSOLIDATOR`；未超限 -> 回流 `SQLEXEC` 重执行。
    """
    err = state.get("error_log", "")
    is_intent_error = bool(
        err
        and (
            "方法论" in err
            or "意图" in err
            or "Gate 1" in err
            or "RANKING" in err
            or (
                "SQL 语义错误" in err
                and "RANKING" in state.get("metadata", {}).get("semantic_alignment", {}).get("query_type", "")
            )
        )
    )
    if is_intent_error:
        if state.get("plan_retry_count", 0) > max_retries or state.get("retry_count", 0) > max_retries:
            logger.warning("🛑 [Graph Route] CRITIC 意图纠偏已达上限，熔断直通 CONSOLIDATOR。")
            return "CONSOLIDATOR"
        logger.info("🔄 [Graph Route] CRITIC 诊断为意图方法论错误，重新进入 PLANNER。")
        return "PLANNER"

    if state.get("sql_retry_count", 0) > max_retries or state.get("retry_count", 0) > max_retries:
        logger.warning("🛑 [Graph Route] CRITIC 执行纠偏已达上限，熔断直通 CONSOLIDATOR。")
        return "CONSOLIDATOR"
    logger.info("🔄 [Graph Route] CRITIC 诊断为执行错误，重新进入 SQLEXEC。")
    return "SQLEXEC"


def route_sqlexec_post(
    state: AuditState,
    max_retries: int = MAX_RETRIES,
    max_tool_steps: int = MAX_TOOL_STEPS,
) -> str:
    """SQLEXEC 节点后的条件路由决策中心。

    按严格优先级判定下一跳：
    0. 命中 `fast_route_id` 或 `synthesis_done` -> 直通 `CONSOLIDATOR`；
    1. 存在 `error_log` 或 `has_error` 且未达重试上限 -> 转入 `CRITIC` 自愈；
    2. `sql_validated` 且已有 `raw_data` 且无错误 -> 物理取证锁定，直通 `CONSOLIDATOR`；
    3. 末条消息仍在调工具时检查 `tool_step_count >= max_tool_steps` 防死循环；
    4. 风险评分触发人工审批 -> 转入 `HUMAN_APPROVAL` 挂起；
    5. `QualityGate.should_trigger_critic` 为真且未超限 -> `CRITIC`，否则 `CONSOLIDATOR`。
    """
    # 0. 快速路由物理直通分流：直接走向 Consolidator，避免二次 LLM 工具综合与循环
    metadata = state.get("metadata") or {}
    if metadata.get("infra_error") or metadata.get("fast_route_id") or metadata.get("synthesis_done"):
        return "CONSOLIDATOR"

    # 如果执行阶段发生错误（包括 Gate 2 拦截或执行报错），且未超限，优先走向 CRITIC 纠偏
    if (state.get("error_log") or state.get("has_error")) and state.get("retry_count", 0) < max_retries:
        logger.info("🔄 [Graph Route] SQLEXEC 校验/执行失败，走向 CRITIC 纠偏。")
        return "CRITIC"

    # [Matt Pocock 极简单一接缝] 若已完成物理取证且无错误，直接前往 CONSOLIDATOR 组织报告，斩断二次 LLM 冗余复述
    if state.get("sql_validated") and state.get("raw_data") and not state.get("error_log"):
        logger.info("🎯 [Graph Route] 物理取证已成功锁定，直接走向 CONSOLIDATOR，避免冗余多轮推理。")
        return "CONSOLIDATOR"

    messages = state.get("messages", [])
    last_msg = messages[-1] if messages else None

    # 1. 如果还在调工具，检查步数上限与重试上限后继续在 SQLEXEC 思考
    if isinstance(last_msg, ToolMessage) or (not isinstance(last_msg, tuple) and getattr(last_msg, "tool_calls", None)):
        if state.get("tool_step_count", 0) >= max_tool_steps:
            logger.warning(f"🛑 [Graph Route] SQLEXEC 工具调用达到上限 ({max_tool_steps})，强制退出循环进入 CONSOLIDATOR。")
            return "CONSOLIDATOR"
        if state.get("retry_count", 0) < max_retries:
            return "SQLEXEC"

    # 1.5 风险截断：如果风险过高，强制进入待审批状态
    if QualityGate.should_trigger_human_approval(state):
        return "HUMAN_APPROVAL"

    # 2. 增强门控：检查错误日志或元数据信心值（single_model 模式跳过非硬错误的推测性 CRITIC 复核）
    if QualityGate.should_trigger_critic(state) and state.get("retry_count", 0) < max_retries:
        try:
            from app.infra.model_pool_router import ModelPoolRouter
            query_text = str(state.get("current_turn_query") or (state.get("metadata") or {}).get("user_question") or "")
            from app.infra.complexity_classifier import ComplexityClassifier
            comp = ComplexityClassifier.classify(query_text) if query_text else "MEDIUM"
            pattern = ModelPoolRouter().resolve_workflow_pattern(
                "critic",
                config={"configurable": {"complexity": comp}},
            )
        except Exception as exc:
            logger.debug(f"[Graph Route] workflow_pattern lookup fallback to cascade: {exc}")
            pattern = "cascade"
        if pattern == "single_model":
            logger.info("⚡ [Graph Route] single_model 模式跳过推测性 CRITIC 复核，直达 CONSOLIDATOR。")
            return "CONSOLIDATOR"
        return "CRITIC"
        
    return "CONSOLIDATOR"
