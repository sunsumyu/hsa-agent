"""
app/coder_agent.py
==================
[V150.0] 审计执行智能体 (Coder Agent)

负责：
1. 动态工具绑定：结合权限管理 (PermissionManager) 下发工具。
2. 物理执行循环：处理工具调用、结果脱敏与异常捕获。
3. 质量门控：集成 SQL Linter、Sequence 验证与数值异常监测。
"""

from typing import Dict, Any, List, Optional
from loguru import logger
from langchain_core.runnables import RunnableConfig

from app.core.llm_provider import llm_provider
from app.core.registry import skill_registry
from app.core.permission_manager import permission_manager
from domains.hsa.skills.schema.schema_injector import schema_injector
from domains.hsa.skills.sql.sql_validator import sql_validator
from app.core.booster import booster
from app.core.structured_tracer import StructuredTracer
from app.core.sql_evidence_resolver import resolve_core_audit_sql

from app.skills.security.probe_guard import is_probe_query
from app.core.guardrails.intent_coverage_guard import EVIDENCE_DEFERRAL_KEY, INTENT_UNRESOLVED_KEY
from domains.hsa.agents.coder_quality_guard import (
    check_pre_execution_gate,
    check_post_execution_gate,
    run_quality_linter,
)
from domains.hsa.agents.coder_prompt_assembler import assemble_coder_prompt
from domains.hsa.agents.fast_route_executor import execute_fast_route_bypass
from domains.hsa.agents.coder_inference_coordinator import coordinate_coder_inference

_CORE_CODER_TOOLS = frozenset({
    "execute_audit_sql",
    "calculator",
    "get_table_schema",
    "audit_medical_rule",
    "query_law_database",
    "query_knowledge_base",
    "run_sandboxed_python_analysis",
})


class AuditCoderAgent:
    """审计执行智能体（Coder Agent）：负责 L1 轨道的工具调度、SQL 生成执行与双层质量门控。

    核心执行链路：
    1. 重试熔断与成果保全（`_handle_max_retries`）：超重试上限时优先保留已有物理取证；
    2. 权限裁剪工具集（`_resolve_coder_tools`）：按用户角色过滤 `_CORE_CODER_TOOLS` 白名单；
    3. 快路直通旁路（`execute_fast_route_bypass`）：命中已知规则时跳过 LLM 直接调用算子；
    4. 推理与 Gate 2 预检（`coordinate_coder_inference` + `check_pre_execution_gate`）；
    5. 并行工具执行与证据提取（`_invoke_tools_parallel` -> `_process_tool_results`）；
    6. Gate 3 语义/数值门控（`check_post_execution_gate`）与状态补丁装配。
    """

    def __init__(self, max_retries: Optional[int] = None):
        """初始化执行智能体，支持显式注入最大重试次数覆盖全局配置。"""
        self._max_retries = max_retries

    @property
    def max_retries(self) -> int:
        """返回生效的最大重试次数（优先使用实例覆盖值，否则读取 `settings.max_agent_retries`）。"""
        from app.core.config import settings
        return self._max_retries if self._max_retries is not None else settings.max_agent_retries

    def _is_probe_query(self, sql: str) -> bool:
        """探测查询识别代理（委托至 `probe_guard.is_probe_query`，识别探库/样例预览 SQL）。"""
        return is_probe_query(sql)

    def _handle_max_retries(
        self,
        state: Dict[str, Any],
        tracer: StructuredTracer,
        retry: int,
    ) -> Dict[str, Any]:
        """重试上限熔断处理器：若前序轮次已成功物理取证，则保全已有成果交付，否则返回 REACHED_MAX_RETRIES。"""
        preserved_raw_data = state.get("raw_data", "")
        has_valid_execution = state.get("sql_validated", False) and bool(preserved_raw_data)
        history_sql = state.get("sql_history", [])
        core_sql = state.get("sql_query", "") or resolve_core_audit_sql(
            history_sql, is_probe_fn=self._is_probe_query
        )
        if has_valid_execution:
            logger.info("✨ [Coder State Safeguard] 达到最大重试次数，但前序已成功物理取证，保全成果完成交付")
            return {
                "error_log": None,
                "sql_validated": True,
                "sql_query": core_sql,
                "sql_history": history_sql,
                "raw_data": preserved_raw_data,
                "retry_count": retry,
                "execution_trace": tracer.to_legacy_list(),
            }
        return {"error_log": "REACHED_MAX_RETRIES", "retry_count": retry + 1}

    def _has_duplicate_sql(self, sql_history: List[str]) -> bool:
        """检测历史 SQL 列表中是否存在完全重复的语句（>=2 次），用于防止复读机循环。"""
        from app.core.guardrails.intent_coverage_guard import has_duplicate_sql
        return has_duplicate_sql(sql_history)

    def _resolve_coder_tools(self, state: Dict[str, Any]) -> List[Any]:
        """根据状态中的 user_id 经 RBAC 权限过滤后，截取核心审计工具白名单。"""
        user_id = (state.get("metadata") or {}).get("user_id", "default_admin")
        all_tools = skill_registry.get_all_skills()
        filtered_tools = permission_manager.filter_skills(user_id, all_tools)
        return [t for t in filtered_tools if getattr(t, "name", "") in _CORE_CODER_TOOLS]

    def _build_pre_check_failure_patch(
        self,
        state: Dict[str, Any],
        pre_check: Any,
        response: Any,
        retry: int,
        tracer: StructuredTracer,
    ) -> Dict[str, Any]:
        """构建 Gate 2 语义预检失败补丁；若已有验证通过的历史取证则优先保全而非覆盖。"""
        history_sql = state.get("sql_history", [])
        preserved_raw_data = state.get("raw_data", "")
        has_valid_execution = state.get("sql_validated", False) and bool(preserved_raw_data)
        if has_valid_execution:
            logger.info("✨ [Gate 2 State Safeguard] 检测到已存在验证通过的有效审计数据，保全已有取证成果")
            return {
                "error_log": None,
                "sql_validated": True,
                "sql_query": history_sql[-1] if history_sql else pre_check.sql_arg,
                "sql_history": history_sql,
                "raw_data": preserved_raw_data,
                "messages": [response],
                "retry_count": retry,
                "execution_trace": tracer.to_legacy_list(),
            }
        return {
            "error_log": pre_check.error,
            "sql_query": pre_check.sql_arg,
            "sql_history": history_sql,
            "raw_data": preserved_raw_data,
            "messages": [response],
            "retry_count": retry + 1,
            "execution_trace": tracer.to_legacy_list(),
        }

    def _build_infra_circuit_break_patch(
        self,
        state: Dict[str, Any],
        processed: Dict[str, Any],
        response: Any,
        retry: int,
        tracer: StructuredTracer,
    ) -> Dict[str, Any]:
        """底层数据引擎不可达时的硬熔断补丁，跳过后续门控与重试并脱敏直出。"""
        safe_msg = processed.get("error_msg") or "当前智能稽核服务暂时不可用，请稍后重试；如持续异常，请联系系统管理员。"
        logger.error("🛑 [Coder Infra Circuit-Break] 底层数据引擎不可达，跳过后续门控与重试，直接熔断返回。")
        return {
            "raw_data": processed["raw_data"],
            "evidence_row_count": processed["evidence_row_count"],
            "sql_query": processed["sql_query"],
            "sql_history": processed["sql_history"],
            "methodology": processed["methodology"],
            "messages": [response] + processed["tool_msgs"],
            "retry_count": retry,
            "sql_validated": False,
            "error_log": safe_msg,
            "execution_trace": tracer.to_legacy_list(),
            "temp_table": state.get("temp_table"),
            "metadata": {
                **(state.get("metadata") or {}),
                "infra_error": True,
                "synthesis_done": True,
                "direct_response": safe_msg,
            },
        }

    def _build_final_state_patch(
        self,
        state: Dict[str, Any],
        processed: Dict[str, Any],
        response: Any,
        retry: int,
        has_duplicate_sql: bool,
        tracer: StructuredTracer,
    ) -> Dict[str, Any]:
        """汇总工具执行产物并生成最终状态补丁，发生错误或重复 SQL 时递增 retry_count。"""
        prev_validated = state.get("sql_validated", False) and bool(state.get("raw_data"))
        final_validated = (not processed["has_error"]) or prev_validated
        final_error_log = None if prev_validated else (processed["error_msg"] if processed["has_error"] else None)
        from domains.hsa.reporting.row_totals_extractor import extract_structured_totals

        structured_totals = processed.get("structured_totals")
        if not structured_totals:
            structured_totals = extract_structured_totals(
                processed["raw_data"],
                sql=processed["sql_query"],
            ) if processed.get("raw_data") else state.get("structured_totals")
        state_patch: Dict[str, Any] = {
            "raw_data": processed["raw_data"],
            "evidence_row_count": processed["evidence_row_count"],
            "structured_totals": structured_totals,
            "sql_query": processed["sql_query"],
            "sql_history": processed["sql_history"],
            "methodology": processed["methodology"],
            "messages": [response] + processed["tool_msgs"],
            "retry_count": retry + 1 if (processed["has_error"] or has_duplicate_sql) else retry,
            "sql_validated": final_validated,
            "error_log": final_error_log,
            "execution_trace": tracer.to_legacy_list(),
            "temp_table": state.get("temp_table"),
            # 推迟采纳状态逐轮刷新：本轮已采纳证据则清空，避免陈旧提示继续回注给 Coder
            "metadata": {
                **(state.get("metadata") or {}),
                EVIDENCE_DEFERRAL_KEY: processed.get("evidence_deferral"),
                INTENT_UNRESOLVED_KEY: processed.get("unresolved_intent_facets") or None,
            },
        }
        if processed.get("retrieved_citations"):
            state_patch["retrieved_citations"] = processed["retrieved_citations"]
        return state_patch

    @staticmethod
    def _build_gate_failure_patch(
        processed: Dict[str, Any],
        response: Any,
        retry: int,
        tracer: StructuredTracer,
        feedback: str,
    ) -> Dict[str, Any]:
        """执行后质量门控拦截补丁：携带定向反思反馈并递增重试计数，交由 CRITIC 诊断。"""
        return {
            "error_log": feedback,
            "sql_query": processed["sql_query"],
            "messages": [response] + processed["tool_msgs"],
            "retry_count": retry + 1,
            "execution_trace": tracer.to_legacy_list(),
        }

    async def execute(self, state: Dict[str, Any], config: RunnableConfig) -> Dict[str, Any]:
        """执行单轮审计代码生成与物理取证闭环（详见类级流程说明）。

        串联快路直通 -> 上下文与工具推理 -> Gate 2 预检 -> 安全并行工具调用 -> 证据提取 -> Gate 3 质量校验。
        """
        tracer = StructuredTracer(
            session_id=state.get("session_id", "default"),
            on_event_cb=getattr(config, "on_trace_update", None),
        )
        retry = state.get("retry_count", 0)
        if retry >= self.max_retries:
            return self._handle_max_retries(state, tracer, retry)

        has_duplicate_sql = self._has_duplicate_sql(state.get("sql_history", []))
        tools = self._resolve_coder_tools(state)

        fast_route_res = await execute_fast_route_bypass(
            state=state, tools=tools, tracer=tracer, retry=retry, is_probe_fn=self._is_probe_query
        )
        if fast_route_res.handled and not fast_route_res.fallback_to_llm:
            return fast_route_res.state_update

        metadata = state.get("metadata") or {}
        prompt_payload = assemble_coder_prompt(state, metadata=metadata)
        with tracer.span("CODER_REASONING", node="CODER") as span:
            inference_res = await coordinate_coder_inference(
                prompt=prompt_payload.prompt_messages,
                state=state,
                config=config,
                tools=tools,
                span=span,
                tracer=tracer,
                is_probe_fn=self._is_probe_query,
            )
            if not inference_res.has_tool_calls:
                return inference_res.direct_return_state
            response = inference_res.response
            pre_check = check_pre_execution_gate(response.tool_calls, state)
            if not pre_check.passed:
                logger.warning(f"🚨 [Gate 2 SQL Semantics Intercept] {pre_check.error}")
                span.fail(pre_check.error)
                return self._build_pre_check_failure_patch(state, pre_check, response, retry, tracer)
            span.set_result(f"生成了 {len(response.tool_calls)} 个工具调用指令")

        with tracer.span("SQL_EXECUTION", node="CODER") as span:
            results = await self._invoke_tools_parallel(response.tool_calls, tools, state)
            span.set_result(f"物理执行完成，获取 {len(results)} 组结果集")

        processed = self._process_tool_results(results, state)
        if processed.get("is_infra_error"):
            return self._build_infra_circuit_break_patch(state, processed, response, retry, tracer)

        with tracer.span("QUALITY_GATE", node="CODER") as span:
            # 1) SQL 物理执行已报错时保留真实错误信号交由 CRITIC 纠偏，严禁用“0 行反思”覆盖语法报错；
            # 2) 中间结果被推迟采纳时证据为空是人为结果，同样跳过零发现反思诊断
            if processed["sql_query"] and not processed.get("evidence_deferral") and not processed.get("has_error"):
                post_check = check_post_execution_gate(
                    sql=processed["sql_query"],
                    methodology=processed["methodology"],
                    raw_data=processed["raw_data"],
                    intent=prompt_payload.audit_intent,
                )
                if not post_check.passed:
                    refl_feedback = post_check.error_feedback or "执行结果异常，触发自愈"
                    logger.warning(f"🚨 [Quality Gate / Reflection Intercept] {refl_feedback}")
                    span.fail(refl_feedback)
                    return self._build_gate_failure_patch(processed, response, retry, tracer, refl_feedback)
                span.set_result("逻辑与数值对齐校验通过")
            elif processed["sql_query"]:
                logger.info("🚧 [IntentCoverage] 中间结果未采纳，本轮跳过执行后质量门控")
                span.set_result("中间结果未采纳，跳过质量门控")
            else:
                logger.info("未执行 SQL 查询，跳过质量门控")
                span.set_result("跳过质量门控")

        return self._build_final_state_patch(state, processed, response, retry, has_duplicate_sql, tracer)

    async def _invoke_tools_parallel(self, tool_calls, tools, state):
        """委托 `audit_tool_executor.invoke_tools_safely` 并行执行工具指令并拦截恶意探库 SQL。"""
        from domains.hsa.agents.audit_tool_executor import invoke_tools_safely
        return await invoke_tools_safely(tool_calls, tools, state, is_probe_fn=self._is_probe_query)

    def _process_tool_results(self, results, state):
        """委托 `ToolEvidenceExtractor` 提取、脱敏并累加工具返回结果与引用台账。"""
        from app.core.tool_engine.tool_evidence_extractor import tool_evidence_extractor
        return tool_evidence_extractor.process(results, state).to_dict()

    def _run_quality_gates(self, sql, methodology, raw_data, trace=None):
        """[向后兼容接口] 委托 `run_quality_linter` 执行静态 SQL 语义与结果对齐检查。"""
        return run_quality_linter(sql=sql, methodology=methodology, raw_data=raw_data)


coder_agent = AuditCoderAgent()
CoderAgent = AuditCoderAgent
