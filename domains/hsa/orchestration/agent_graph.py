"""
app/orchestration/agent_graph.py
================================
Argus-Agent 医保智能审计 LangGraph 主状态机定义与节点编排入口。

主图拓扑结构（以 ALIGNER 为统一入口）：
  ALIGNER
    ├─ [直通/汇编] ──────────────────────> REPORTER -> END
    ├─ [L2 异构多专家] ─> MULTI_AGENT_HUB -> CONSOLIDATOR -> REPORTER -> END
    └─ [L0/L1 常规] ────> PLANNER
                            ├─ [Gate 1 失败] ─> CRITIC <-> (PLANNER | SQLEXEC)
                            ├─ [规划通过] ────> SQLEXEC
                            │                    ├─ [Gate 2/3 失败] ─> CRITIC
                            │                    ├─ [高风险挂起] ────> HUMAN_APPROVAL -> END
                            │                    └─ [取证锁定] ──────> CONSOLIDATOR -> REPORTER -> END
                            └─ [熔断直通] ────> CONSOLIDATOR -> REPORTER -> END
"""

import operator
import os
import re
from typing import Annotated, Dict, List, Any, Optional
from langchain_core.messages import BaseMessage, HumanMessage, AIMessage, SystemMessage, ToolMessage
from langchain_core.runnables import RunnableConfig
from loguru import logger
import app.core.logging_config 
import asyncio
import sys

from domains.hsa.state.case_state import (
    AuditState,
    AuditFinding,
    AuditReport,
    AuditFeedback,
)
from app.core.registry.schema_registry import schema_registry
from app.core.prompts import CODER_PROMPT
from app.skills.security import SQLGuardian, SecurityViolationError
from domains.hsa.reporting.report_renderer import report_renderer as _report_renderer
from domains.hsa.skills.federated.fast_router import RouteType
from domains.hsa.skills.schema.schema_injector import schema_injector as _schema_injector
from app.core.structured_tracer import StructuredTracer
from app.core.pipeline_tracker import pipeline_tracker  # [V178.10] 管线追踪
from app.core.context.gates import QualityGate
from app.core.config import settings
from app.core.governance.human_gate import human_gate
from app.core.task_pool import task_pool
from langgraph.graph import StateGraph, END

# --- 常量配置 ---
# [Matt Pocock 刚性熔断接缝] 生产交互单轮微调最多 1 次，严禁多轮乒乓死循环
MAX_RETRIES = min(settings.max_agent_retries, 1)

def _record_usage_with_budget(role: str, response: Any, model_id: str, prompt: Any = ""):
    """[兼容性接口] 供外部脚本(如 Benchmark) 拦截或手动记录用量。内部节点已切换至 LLMProvider。"""
    from app.infra.usage_tracker import usage_tracker
    usage = getattr(response, "usage_metadata", {})
    if not usage and hasattr(response, "response_metadata"):
         usage = response.response_metadata.get("token_usage", {})
         
    in_t = usage.get("input_tokens", usage.get("prompt_tokens", 0))
    out_t = usage.get("output_tokens", usage.get("completion_tokens", 0))
    
    usage_tracker.record_usage(model_id, in_t, out_t, prompt=prompt, response_text=str(getattr(response, "content", "")))

# ============================================================
# 节点定义 (全量委托至各 Agent 模块)
# ============================================================

async def planner_node(state: AuditState, config: RunnableConfig):
    """[V168.1] 审计规划节点：完成模型分级路由、任务拆解与 Gate 1 意图对齐校验。

    输入依赖：`state["metadata"]["user_question"]`、历史消息及可选手动 `model_id`。
    核心流程：
    1. 若命中 `synthesis_done`（底稿汇编/便签直通），跳过规划直接返回阶段性汇总任务；
    2. 否则调用 `fast_router.classify` 进行轻重模型分层，并将 `model_tier` 写入 `metadata`；
    3. 委托 `planner_agent.plan()` 生成方法论（`methodology`）与任务列表（`tasks`）；
    4. 执行 Gate 1（`QualityGate.validate_intent`），不通过则递增 `plan_retry_count` 触发 CRITIC 自愈。
    """
    from domains.hsa.agents.planner_agent import planner_agent
    from domains.hsa.skills.federated.fast_router import fast_router

    pipeline_tracker.on_node_start("PLANNER", state)  # [V178.10]

    # 1. 获取基础信息
    metadata = state.get("metadata") or {}
    user_question = metadata.get("user_question")

    # [SPEC-227 直通分流] 底稿汇编与便签回溯无需规划 SQL，直接放行
    if metadata.get("synthesis_done"):
        result = {
            "tasks": ["直通汇编阶段性审计成果"],
            "methodology": "多轮核查事实汇总与客观度量归集",
            "error_log": None
        }
        pipeline_tracker.on_node_end("PLANNER", state, result)
        return result

    # 检查是否已存在手动指定的 model_id
    manual_model = config.get("configurable", {}).get("model_id")

    # 2. 如果没有手动指定，则执行智能路由分流
    if not manual_model and user_question:
        route = fast_router.classify(user_question)
        logger.info(f"🚦 [SmartRouter] 任务分流决策: {route.model_tier} (原因: {route.reason})")

        # 将路由决策持久化到 Metadata 中，llm_provider.chat 将自动读取
        if "metadata" not in state or state["metadata"] is None:
            state["metadata"] = {}
        state["metadata"]["model_id"] = route.model_tier
        state["metadata"]["routing_info"] = route.reason

    from app.api.stream_protocol_renderer import emit_progress_status

    await emit_progress_status("PLANNER", "正在识别核查维度与指标口径...", config)
    result = await planner_agent.plan(state, config)

    # [V2.0 NEW] Gate 1: 校验意图与方法论的一致性
    await emit_progress_status("PLANNER", "核查方案已生成，正在校验逻辑口径...", config)
    temp_state = state.copy()
    temp_state.update(result)
    from app.core.context.gates import QualityGate
    validation_res = QualityGate.validate_intent(temp_state)
    if not validation_res.get("passed", True):
        gate_error = validation_res.get("error") or "意图校验失败"
        logger.warning(f"🚨 [Gate 1 Intent Intercept] {gate_error}")
        result["error_log"] = gate_error
        result["retry_count"] = state.get("retry_count", 0) + 1
        result["plan_retry_count"] = state.get("plan_retry_count", 0) + 1
    else:
        result["error_log"] = None
    # 上游规划完成进入 SQLEXEC 前重置单阶段工具调用步数
    result["tool_step_count"] = 0

    pipeline_tracker.on_node_end("PLANNER", state, result)  # [V178.10]
    return result

async def aligner_node(state: AuditState, config: RunnableConfig):
    """[V227.0] 前置语义对齐与状态治理节点：主图入口，负责多轮消解与执行层级分流。

    委托 `orchestrate_aligner_node` 依次执行：
    1. 多轮指代消解与场景切换识别（`coreference_rewriter`）；
    2. 非取证轮次拦截直通（闲聊/便签/底稿汇编直接标记 `synthesis_done`）；
    3. 四层白盒语义漏斗对齐（ICD-10 映射 + 图谱机构侧载临时表）；
    4. L0/L1/L2 执行层级定级并复位单轮计数器。
    """
    from domains.hsa.agents.aligner_node_orchestrator import orchestrate_aligner_node

    pipeline_tracker.on_node_start("ALIGNER", state)  # [V178.10]
    result = await orchestrate_aligner_node(state, config)
    pipeline_tracker.on_node_end("ALIGNER", state, result)
    return result

async def sqlexec_node(state: AuditState, config: RunnableConfig):
    """[V150.0] 审计执行节点：负责 SQL 生成、安全门控、物理查询与 Gate 3 结果校验。

    执行双模式分派：
    - 当 `settings.use_execution_subgraph=True` 时，委托给信息隐藏子图 `execution_engine_node`
      在子图内部闭环完成 CODER <-> GATE <-> CRITIC 微循环；
    - 默认主干模式委托 `coder_agent.execute()` 执行单步取证，随后运行 Gate 3
      （`QualityGate.validate_result_matching`）核验查询结果与原始审计意图是否匹配，
      并递增单阶段 `tool_step_count` 防止 ReAct 死循环。
    """
    pipeline_tracker.on_node_start("SQLEXEC", state)  # [V178.10]

    # [Matt Pocock Deep Module] 当开启子图架构时，直接委托给 Execution Subgraph
    if getattr(settings, "use_execution_subgraph", False):
        from domains.hsa.orchestration.subgraphs.execution_subgraph import execution_engine_node
        res = await execution_engine_node(state, config)
        logger.info(f"🔍 [DEBUG Graph Subgraph] sqlexec_node returned: sql_query = {repr(res.get('sql_query'))}")
        pipeline_tracker.on_node_end("SQLEXEC", state, res)
        return res

    from app.api.stream_protocol_renderer import emit_progress_status
    from domains.hsa.agents.coder_agent import coder_agent

    await emit_progress_status("SQLEXEC", "正在生成并执行数据取证查询...", config)
    res = await coder_agent.execute(state, config)

    # [V2.0 NEW] Gate 3: 执行结果与原始意图的一致性校验
    if res.get("error_log"):
        await emit_progress_status("SQLEXEC", "数据取证查询执行失败，正在尝试自动纠偏...", config)
    else:
        await emit_progress_status("SQLEXEC", "已完成数仓检索，正在核对结果一致性...", config)
        temp_state = state.copy()
        temp_state.update(res)
        from app.core.context.gates import QualityGate
        validation_res = QualityGate.validate_result_matching(temp_state)
        if not validation_res.get("passed", True):
            gate_error = validation_res.get("error") or "结果与意图对齐校验失败"
            logger.warning(f"🚨 [Gate 3 Result Intercept] {gate_error}")
            await emit_progress_status("SQLEXEC", "结果一致性校验未通过，正在尝试纠偏...", config)
            res["error_log"] = gate_error
            res["retry_count"] = state.get("retry_count", 0) + 1
            res["sql_retry_count"] = state.get("sql_retry_count", 0) + 1

    res["tool_step_count"] = state.get("tool_step_count", 0) + 1
    logger.info(f"🔍 [DEBUG Graph] sqlexec_node returned: sql_query = {repr(res.get('sql_query'))}")
    pipeline_tracker.on_node_end("SQLEXEC", state, res)  # [V178.10]
    return res

async def critic_node(state: AuditState, config: RunnableConfig):
    """[V150.0] 反思自愈节点：委托 `reflection_agent.reflect()` 诊断失败根因并产出纠偏指令。

    当 PLANNER（Gate 1）或 SQLEXEC（Gate 2/3 或 SQL 执行异常）报错时进入本节点，
    生成 `[CRITIC 反馈]` 并重置 `tool_step_count=0`，随后由 `route_critic_post` 决定回流
    PLANNER（意图错误）还是 SQLEXEC（语法/字段错误）。
    """
    from domains.hsa.agents.reflection_agent import reflection_agent
    pipeline_tracker.on_node_start("CRITIC", state)  # [V178.10]
    result = await reflection_agent.reflect(state, config)
    result["tool_step_count"] = 0
    pipeline_tracker.on_node_end("CRITIC", state, result)  # [V178.10]
    return result

async def multi_agent_hub_node(state: AuditState, config: RunnableConfig):
    """[V230.0] L2 异构多专家协同中枢节点：串联图谱侦查、并发数仓核算与政策盲审复核。

    当 ALIGNER 判定 `execution_tier == "L2_MULTI_AGENT"`（如团伙欺诈、全面飞检或需临床豁免剔除）时激活，
    委托 `multi_agent_hub.execute_hub()` 在各专员上下文物理隔离的前提下完成协同取证与打回重算。
    """
    from domains.hsa.multi_agent.hub_orchestrator import multi_agent_hub
    pipeline_tracker.on_node_start("MULTI_AGENT_HUB", state)
    result = await multi_agent_hub.execute_hub(state, config)
    pipeline_tracker.on_node_end("MULTI_AGENT_HUB", state, result)
    return result


async def reporter_node(state: AuditState, config: RunnableConfig):
    """[V150.0] 报告渲染节点：委托 `orchestrate_reporter_node` 执行确定性对账与五章节输出。

    核心职责：优先处理 `synthesis_done` 直通回复；常规路径先用 `AuditMetricEvaluator` 核算
    真实底层条数与涉案金额，再调用 LLM 生成简短结论摘要，最后经引文门禁与语义一致性核验输出报告。
    """
    logger.info(f"🔍 [DEBUG Graph] reporter_node received: sql_query = {repr(state.get('sql_query'))}")
    pipeline_tracker.on_node_start("REPORTER", state)

    from domains.hsa.reporting.reporter_node_orchestrator import orchestrate_reporter_node
    result = await orchestrate_reporter_node(state, config, max_retries=MAX_RETRIES)

    pipeline_tracker.on_node_end("REPORTER", state, result)
    return result


async def consolidator_node(state: AuditState, config: RunnableConfig):
    """[V150.0] 经验固化节点：委托 `consolidator_agent.consolidate()` 沉淀可复用审计知识。

    若本轮为 `synthesis_done` 直通汇编则直接跳过；否则在通过 SQL 防投毒门禁校验后，
    将成功的 `(问题, 任务, SQL)` 写入 FAISS 经验库、动作缓存与长期 Episodic Memory。
    """
    from domains.hsa.agents.consolidator_agent import consolidator_agent
    pipeline_tracker.on_node_start("CONSOLIDATOR", state)  # [V178.10]
    metadata = state.get("metadata") or {}
    if metadata.get("synthesis_done"):
        result = {"error_log": None}
        pipeline_tracker.on_node_end("CONSOLIDATOR", state, result)
        return result
    result = await consolidator_agent.consolidate(state)
    pipeline_tracker.on_node_end("CONSOLIDATOR", state, result)  # [V178.10]
    return result

async def human_approval_node(state: AuditState, config: RunnableConfig):
    """[V173.1] 人机协作挂起节点（HITL）：触发高风险门控时将任务提交至 TaskPool 并暂停图执行。

    写入 `is_awaiting_human=True` 与 `next_step="AWAITING_REVISION"`，输出三段式交接摘要供前端渲染人工复核卡片。
    """
    thread_id = config.get("configurable", {}).get("thread_id", "unknown")
    reason = state.get("error_log") or "触发高风险审计门控，需要人工复核"
    meta = state.get("metadata") or {}
    goal = meta.get("user_question") or "当前医保专项核查"
    row_count = int(state.get("evidence_row_count") or 0)
    completed = f"已锁定证据 {row_count} 行" if state.get("raw_data") else "尚未形成有效取证数据"
    handoff_summary = (
        f"【核查目标】{goal}\n"
        f"【已完成】{completed}\n"
        f"【待办指引】{reason}，请审核后决定放行、补充条件或终止任务。"
    )

    approval_payload = human_gate.build_graph_payload(
        "hsa_high_risk_audit",
        risk_reason=str(reason),
        summary=handoff_summary,
    )

    task_pool.submit_task(thread_id, state, handoff_summary)

    return {
        "is_awaiting_human": True,
        "next_step": "AWAITING_REVISION",
        "metadata": {
            **(state.get("metadata") or {}),
            "hitl_handoff": handoff_summary,
            "hitl_payload": approval_payload.model_dump(),
        },
        "error_log": f"已挂起：\n{handoff_summary}",
    }

# ============================================================
# 路由逻辑与工作流构建 (委托至 graph_route_coordinator 深模块)
# ============================================================
from domains.hsa.orchestration.graph_route_coordinator import (
    route_aligner_post as _route_aligner_post,
    route_planner_post as _route_planner_post,
    route_critic_post as _route_critic_post,
    route_sqlexec_post as _route_sqlexec_post,
)

def _guarded_node(node_name: str, fn):
    """Wrap a LangGraph node so its returned state patch is filtered by StateWriteGuard."""
    import functools
    import inspect
    from app.core.state_governance import guard_state_patch

    if inspect.iscoroutinefunction(fn):
        @functools.wraps(fn)
        async def _async_wrapper(*args, **kwargs):
            res = await fn(*args, **kwargs)
            return guard_state_patch(node_name, res, strict=False)
        return _async_wrapper

    @functools.wraps(fn)
    def _sync_wrapper(*args, **kwargs):
        res = fn(*args, **kwargs)
        return guard_state_patch(node_name, res, strict=False)
    return _sync_wrapper


def _register_graph_nodes(wf: StateGraph) -> None:
    """向 LangGraph StateGraph 注册全量 8 个核心业务与治理节点。"""
    wf.add_node("PLANNER", _guarded_node("PLANNER", planner_node))
    wf.add_node("ALIGNER", _guarded_node("ALIGNER", aligner_node))
    wf.add_node("MULTI_AGENT_HUB", _guarded_node("MULTI_AGENT_HUB", multi_agent_hub_node))
    wf.add_node("SQLEXEC", _guarded_node("SQLEXEC", sqlexec_node))
    wf.add_node("CRITIC", _guarded_node("CRITIC", critic_node))
    wf.add_node("REPORTER", _guarded_node("REPORTER", reporter_node))
    wf.add_node("CONSOLIDATOR", _guarded_node("CONSOLIDATOR", consolidator_node))
    wf.add_node("HUMAN_APPROVAL", _guarded_node("HUMAN_APPROVAL", human_approval_node))


def _build_workflow_skeleton() -> StateGraph:
    """构建未编译的 `StateGraph(AuditState)` 骨架，定义全部条件边与熔断出口。"""
    wf = StateGraph(AuditState)
    _register_graph_nodes(wf)

    wf.set_entry_point("ALIGNER")
    wf.add_conditional_edges(
        "ALIGNER",
        _route_aligner_post,
        {
            "PLANNER": "PLANNER",
            "MULTI_AGENT_HUB": "MULTI_AGENT_HUB",
            "REPORTER": "REPORTER",
        },
    )
    wf.add_edge("MULTI_AGENT_HUB", "CONSOLIDATOR")
    wf.add_conditional_edges(
        "PLANNER",
        _route_planner_post,
        {
            "CRITIC": "CRITIC",
            "SQLEXEC": "SQLEXEC",
            "CONSOLIDATOR": "CONSOLIDATOR"
        }
    )
    wf.add_conditional_edges(
        "SQLEXEC",
        _route_sqlexec_post,
        {
            "SQLEXEC": "SQLEXEC",
            "CRITIC": "CRITIC",
            "CONSOLIDATOR": "CONSOLIDATOR",
            "HUMAN_APPROVAL": "HUMAN_APPROVAL"
        }
    )
    wf.add_edge("HUMAN_APPROVAL", END)
    wf.add_conditional_edges(
        "CRITIC",
        _route_critic_post,
        {
            "PLANNER": "PLANNER",
            "SQLEXEC": "SQLEXEC",
            "CONSOLIDATOR": "CONSOLIDATOR",
        }
    )
    wf.add_edge("CONSOLIDATOR", "REPORTER")
    wf.add_edge("REPORTER", END)
    return wf

def build_graph():
    """构建并编译无 Checkpointer 的默认内存主图实例。"""
    return _build_workflow_skeleton().compile()

workflow = build_graph()

def get_graph_executor(checkpointer=None, model_id: Optional[str] = None):
    """获取图执行器实例与默认模型标识。

    Args:
        checkpointer: 可选的 LangGraph 状态持久化器（SQLite/Postgres/MemorySaver）；
                      传入时按需重新编译绑定持久化层，否则复用模块级无状态 `workflow`。
        model_id: 可选的模型 ID 覆盖值。
    """
    executor = _build_workflow_skeleton().compile(checkpointer=checkpointer) if checkpointer else workflow
    return executor, (model_id or "default")

class AgentGraph:
    """面向旧版调用方保留的轻量级图构建包装类。"""
    def __init__(self, model_id: str = None): self.model_id = model_id
    def compile(self, checkpointer=None):
        """返回已编译的默认工作流实例。"""
        return workflow
