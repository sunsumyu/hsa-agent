"""
app/planner_agent.py
====================
[V150.0] 审计规划智能体 (Planner Agent)

负责：
1. 语义缓存拦截：识别已解决的重复问题。
2. 快速路由分流：将标准规则任务导向确定性算子。
3. 动态审计规划：根据问题复杂度（Heavy/Light）执行任务拆解与方法论构建。
"""

from typing import Dict, Any, List, Optional
import re
import os
from loguru import logger
from langchain_core.messages import SystemMessage, HumanMessage, AIMessage

from domains.hsa.skills.federated.fast_router import fast_router, RouteType
from app.core.structured_tracer import StructuredTracer
from app.core.sql_evidence_resolver import resolve_user_query
from domains.hsa.agents.planner_evaluator import evaluate_action_cache, parse_planner_response
from domains.hsa.agents.planner_context_assembler import (
    assemble_planner_context,
    format_compact_plan_message,
)
from app.core.llm_provider import llm_provider

class AuditPlannerAgent:
    """审计规划智能体：负责将用户审计需求拆解为可执行的核查路径与方法论。

    三级漏斗规划策略（按命中优先级递减）：
    1. 语义动作缓存检查（`evaluate_action_cache`）：命中同版本历史成功路径时零 LLM 消耗直接复用；
    2. 快速规则路由（`fast_router.classify`）：命中确定性规则或异常检测算子时跳过 LLM 规划直通算子；
    3. 动态 LLM 规划（`assemble_planner_context` + `llm_provider.chat`）：限幅 600 token 输出精简方法论与
       最多 3 条子任务（`tasks[:3]`），并通过紧凑规划消息隔离上下文，防止下游 Coder 提示词膨胀。
    """

    def __init__(self):
        """初始化规划智能体（无状态门面，依赖底层全局注册服务）。"""
        pass

    async def plan(self, state: Dict[str, Any], config: Any) -> Dict[str, Any]:
        """执行三级规划流水线（缓存拦截 -> 快速路由 -> 有界 LLM 规划），返回 tasks 与 methodology。"""
        # 初始化结构化追踪器
        tracer = StructuredTracer(
            session_id=state.get("session_id", "default"),
            on_event_cb=getattr(config, "on_trace_update", None)
        )
        
        # [SPEC-227 SSOT] 优先读取当前轮次确定性命题，废除正向遍历首条提问的锁死缺陷
        user_input = resolve_user_query(state)

        if not user_input:
            return {"error_log": "未获取到用户审计需求", "tasks": []}

        # 1. 语义缓存检查 (Action Compression - Matt Pocock 确定性接缝)
        with tracer.span("CACHE_CHECK", node="PLANNER") as span:
            cached_plan = evaluate_action_cache(user_input, target_prompt_ver="2.0")
            if cached_plan:
                span.set_result("命中经验缓存")
            else:
                span.set_result("未命中缓存")

        if cached_plan:
            # [FIX-TRACE] to_legacy_list 必须在 span 提交后调用：
            # 否则 CACHE_CHECK 事件尚未入列，命中分支的执行轨迹恒为空
            return {
                **cached_plan,
                "execution_trace": tracer.to_legacy_list(),
            }

        # 2. Fast Route 快速路由
        route = fast_router.classify(user_input)
        if route.route_type != RouteType.UNKNOWN:
            logger.success(f"🚀 [Planner] 命中快速路由 [{route.target_id}]")
            task_desc = f"使用 audit_medical_rule 工具，规则ID: {route.target_id}" if route.route_type == RouteType.KNOWN_RULE else f"使用 run_anomaly_detection 工具，算法ID: {route.target_id}"
            
            return {
                "tasks": [task_desc],
                "metadata": {
                    "fast_route_id": route.target_id,
                    "fast_route_type": route.route_type.value,
                    "extra_filters": route.extra_filters,
                    "user_question": user_input,
                },
                "messages": []
            }

        # 3. LLM 动态规划路径 [Matt Pocock Deep Module: planner_context_assembler]
        with tracer.span("LLM_PLANNING", node="PLANNER") as span:
            ctx_payload = await assemble_planner_context(state, user_input=user_input)

            # 调用统一 Provider (严格施加预算限制，防止生成 4K 冗余长文)
            response = await llm_provider.chat(
                role=ctx_payload.role,
                messages=ctx_payload.prompt_messages,
                config=config,
                state=state,
                max_tokens=600  # [V220.0 瘦身] 严格限制规划输出预算，阻断对后续 Coder 输入的 4K 污染
            )

            content = str(response.content)

            # 解析响应 [Matt Pocock Deep Module: planner_evaluator]
            methodology, tasks = parse_planner_response(content)
            span.set_result(f"完成路径规划，生成任务 {len(tasks)} 条")

        # [V220.0 Matt Pocock 局部性优化] 向后序 Coder 仅传递精简紧凑的规划决策，彻底阻断上下文滚雪球
        compact_msg = format_compact_plan_message(methodology, tasks)

        return {
            "tasks": tasks[:3],
            "methodology": methodology,
            "business_scope": "",
            "messages": [compact_msg],
            "execution_trace": tracer.to_legacy_list()
        }

# 单例导出
planner_agent = AuditPlannerAgent()
