"""
domains/hsa/plugin.py
=====================
Pluggable DomainPlugin implementation for the HSA (医保合规审计) domain.
"""

from __future__ import annotations

from typing import Any, AsyncGenerator, Dict, List, Optional, Tuple

from app.core.container import ServiceProvider
from cores.domains.registry import DomainEgressSpec, DomainPlugin


def _extract_live_eval_totals(raw_data: Any, sql: Optional[str]) -> Tuple[Optional[int], float]:
    """从图状态 raw_data 中确定性提取 (笔数, 金额)，委托 row_totals_extractor 单一事实源。"""
    from domains.hsa.reporting.row_totals_extractor import extract_structured_totals

    totals = extract_structured_totals(raw_data, sql=sql)
    return totals.get("record_count"), float(totals.get("total_amount") or 0.0)


def _build_live_tool_traces(final_state: Dict[str, Any]) -> List[Any]:
    """将执行器图状态中的 SQL 历史与重试信息映射为 ToolCallTrace 列表。"""
    from app.core.evaluation.models import ToolCallTrace

    sql_query = final_state.get("sql_query") or ""
    sql_history = list(final_state.get("sql_history") or [])
    if not sql_query and not sql_history:
        return []

    retry_count = int(final_state.get("retry_count") or 0)
    has_error = bool(final_state.get("error_log"))
    sql_validated = final_state.get("sql_validated")
    final_ok = (not has_error) and (sql_validated is not False)
    first_ok = final_ok and retry_count == 0
    healed = final_ok and not first_ok

    return [
        ToolCallTrace(
            tool_name="clickhouse_sql_query",
            first_attempt_succeeded=first_ok,
            final_succeeded=final_ok,
            healed=healed,
            error_type=str(final_state.get("error_log"))[:80] if has_error else None,
        )
    ]


class HSADomainPlugin(DomainPlugin):
    """HSA medical insurance audit domain plugin."""

    name = "audit"
    display_name = "医保基金智能审计 (HSA Audit)"
    match_priority = 100

    def get_egress_spec(self) -> DomainEgressSpec:
        from app.api.egress.policy import DEFAULT_ANSWER_PROFILE

        return DomainEgressSpec(
            answer_profiles={"audit": DEFAULT_ANSWER_PROFILE},
            deliverable_nodes=frozenset({"REPORTER"}),
        )

    def register_services(self) -> None:
        """Register HSA-specific audit skills and report renderer into ServiceProvider."""
        ServiceProvider.register(
            "fast_router",
            lambda: __import__("domains.hsa.skills.federated.fast_router", fromlist=["FastAuditRouter"]).FastAuditRouter(),
        )
        ServiceProvider.register(
            "schema_injector",
            lambda: __import__("domains.hsa.skills.schema.schema_injector", fromlist=["SchemaInjector"]).SchemaInjector(),
        )
        ServiceProvider.register(
            "schema_manager",
            lambda: __import__("domains.hsa.skills.schema.schema_manager", fromlist=["SchemaManager"]).SchemaManager(),
        )
        ServiceProvider.register(
            "sql_validator",
            lambda: __import__("domains.hsa.skills.sql.sql_validator", fromlist=["SQLLogicValidator"]).SQLLogicValidator(),
        )
        from app.core.memory.consolidation_guard import register_sql_linter
        from domains.hsa.skills.sql.sql_validator import run_sql_linter_pipeline

        register_sql_linter(run_sql_linter_pipeline)
        ServiceProvider.register(
            "rule_engine",
            lambda: __import__("domains.hsa.skills.rules.audit_rules", fromlist=["AuditRuleEngine"]).AuditRuleEngine(),
        )
        ServiceProvider.register(
            "anomaly_detector",
            lambda: __import__("domains.hsa.skills.rules.anomaly_algorithms", fromlist=["AnomalyAlgorithmEngine"]).AnomalyAlgorithmEngine(),
        )
        ServiceProvider.register(
            "report_renderer",
            lambda: __import__("domains.hsa.reporting.report_renderer", fromlist=["AuditReportRenderer"]).AuditReportRenderer(),
        )
        ServiceProvider.register(
            "report_synthesizer",
            lambda: __import__("domains.hsa.reporting.report_synthesizer", fromlist=["report_synthesizer"]).report_synthesizer,
        )
        ServiceProvider.register(
            "graph_state_orchestrator",
            lambda: __import__("domains.hsa.orchestration.graph_state_orchestrator", fromlist=["graph_state_orchestrator"]).graph_state_orchestrator,
        )
        ServiceProvider.register(
            "audit_note_store",
            lambda: __import__("domains.hsa.skills.federated.audit_note_store", fromlist=["audit_note_store"]).audit_note_store,
        )
        ServiceProvider.register(
            "sql_security_gateway",
            lambda: __import__("domains.hsa.skills.sql.sql_security_gateway", fromlist=["sql_security_gateway"]).sql_security_gateway,
        )
        ServiceProvider.register(
            "funnel_aligner_cls",
            lambda: __import__("domains.hsa.context.funnel_medical_aligner", fromlist=["FunnelMedicalAligner"]).FunnelMedicalAligner,
        )
        ServiceProvider.register(
            "expand_intent_fn",
            lambda: __import__("domains.hsa.infra.medical_intent_lexicon", fromlist=["expand_medical_intent"]).expand_medical_intent,
        )
        ServiceProvider.register(
            "domain_tools_modules",
            lambda: (__import__("domains.hsa.skills.federated.tools", fromlist=["tools"]),),
        )
        ServiceProvider.register(
            "field_kg",
            lambda: __import__("domains.hsa.infra.field_knowledge_graph", fromlist=["FieldKnowledgeGraph"]).FieldKnowledgeGraph(),
        )
        ServiceProvider.register(
            "db_client_factory",
            lambda: __import__("domains.hsa.infra.db_conn", fromlist=["get_clickhouse_client"]).get_clickhouse_client,
        )
        ServiceProvider.register(
            "neo4j_ontology_provider",
            lambda: __import__("domains.hsa.infra.neo4j_ontology_provider", fromlist=["neo4j_ontology_provider"]).neo4j_ontology_provider,
        )

    def matches_chat_request(self, model_id: Optional[str], message: str) -> bool:
        # HSA is the default audit domain whenever enabled and not explicitly claimed by another domain.
        return True

    async def coordinate_stream(
        self,
        *,
        request: Any,
        background_tasks: Any,
        session_id: str,
        model_id: Optional[str],
        message: str,
        stream_format: str = "auto",
        is_sse: bool = False,
        user_id: Optional[str] = None,
        audience: Any = None,
    ) -> AsyncGenerator[str, None]:
        from domains.hsa.api.hsa_stream_coordinator import hsa_stream_coordinator

        async for chunk in hsa_stream_coordinator.coordinate_stream(
            request=request,
            background_tasks=background_tasks,
            session_id=session_id,
            model_id=model_id,
            message=message,
            is_sse=is_sse,
            user_id=user_id,
            audience=audience,
        ):
            yield chunk


    def get_eval_runners(self):
        async def _invoke_hsa_live_agent(question: str):
            import uuid
            from app.core.state_governance import build_initial_audit_state
            from domains.hsa.orchestration.agent_graph import get_graph_executor

            executor, _ = get_graph_executor()
            session_id = f"eval-{uuid.uuid4().hex[:10]}"
            init_state = build_initial_audit_state(question, session_id=session_id)
            final_state = await executor.ainvoke(
                init_state,
                config={"configurable": {"thread_id": session_id}, "recursion_limit": 50},
            )
            structured = final_state.get("structured_totals")
            if isinstance(structured, dict) and (structured.get("record_count") is not None or structured.get("total_amount")):
                det_count = structured.get("record_count")
                det_sum = float(structured.get("total_amount") or 0.0)
            else:
                det_count, det_sum = _extract_live_eval_totals(
                    final_state.get("raw_data"),
                    sql=final_state.get("sql_query"),
                )
            tool_traces = _build_live_tool_traces(final_state)
            messages = final_state.get("messages") or []
            response_text = str(getattr(messages[-1], "content", "") or "") if messages else ""
            return {
                "final_sql": final_state.get("sql_query") or "",
                "response_text": response_text,
                "citation_ledger": final_state.get("retrieved_citations") or [],
                "tool_traces": tool_traces,
                "audit_result": {
                    "total_amount": det_sum,
                    "det_count": det_count,
                },
                "refused": bool(final_state.get("turn_type") == "refusal" or not final_state.get("sql_query")),
            }

        return {"hsa_live_agent": _invoke_hsa_live_agent}

    def get_prompts_dir(self):
        from pathlib import Path

        return Path(__file__).resolve().parent / "configs" / "prompts"

    def get_config_paths(self):
        from pathlib import Path

        cfg_dir = Path(__file__).resolve().parent / "configs"
        return {
            "rules_dir": cfg_dir / "rules",
            "routing_rules_path": cfg_dir / "routing_rules.yaml",
            "schema_registry_path": cfg_dir / "schema_registry.yaml",
            "archetypes_path": cfg_dir / "audit_archetypes.yaml",
            "semantic_kb_path": cfg_dir / "audit_knowledge_base.json",
            "policy_registry_path": "domains/hsa/configs/policy_registry.yaml",
        }

    def get_persona_prompts(self):
        return {
            "dietary_reply": (
                "哈哈，高蛋白又低脂，确实美味又健康！\n\n"
                "已为您更新用户画像记忆：偏好【{fav_item}】。\n\n"
                "不过作为您的 **Argus 医保智能稽核助手**，我的核心专长是帮您分析医疗结算数据、识别违规骗保行为或出具标准审计底稿。\n"
                "请问有什么具体的医保数据需要我为您排查分析吗？"
            ),
            "greeting_reply": (
                "您好！我是您的 **Argus 智能医保稽核助手**。\n\n"
                "我可以帮您排查冒名就医、过度诊疗、男性结算妇科用药、违规大额结算等欺诈风险，也可以按您的要求生成专业审计底稿或图表。\n\n"
                "请问您想先从哪项数据核查开始？"
            ),
            "intro_reply": (
                "我是 **Argus 医保大数据智能稽核智能体**。\n\n"
                "- 📊 **核心专长**：医保结算明细全量穿透、跨表关联异常检测、欺诈团伙线索挖掘；\n"
                "- 🛡️ **内控合规**：严格遵循《医疗保障基金使用监督管理条例》，提供事实可回溯的审计证据链；\n"
                "- 📝 **成果沉淀**：支持多轮对话动态下钻、外部便签固化以及一键出具标准审计工作底稿。\n\n"
                "您可以直接输入业务问题，例如：*『查一下今年报销金额大于5000元的大额结算名单』* 开始核查。"
            ),
            "default_reply": (
                "收到您的消息！作为专职于医保大数据核查与风控分析的智能助手，我主要专注于医保数据的穿透、违规线索分析与审计底稿编制。\n\n"
                "如果您有涉及定点医疗机构诊疗异常、药品耗材结算或医保基金稽核的业务需求，请随时告诉我！"
            ),
            "preference_reply": (
                "✅ 已为您更新系统偏好设置！\n\n"
                "**已记录的偏好规则**：\n> {pref_text}\n\n"
                "后续出具核查报告与数据呈现时，将自动遵循此设定。您可以继续提交具体的医保核查任务。"
            ),
            "security_block_reply": (
                "🛡️ **[安全审计拦截提示]**：系统检测到输入包含高危破坏性指令（敏感 DDL / 注入字符）或越权规避指令。\n\n"
                "- **拦截原因**：依据《医疗保障基金智能审核合规安全规范》，系统已启用 AST 静态沙箱保护，严禁执行破坏性删表、元数据越权或非医保审计类指令；\n"
                "- **处理结果**：已在网关层成功阻断该危险操作，系统物理数据库与当前会话审计上下文均完好无损，请继续提交合规的医保核查任务。"
            ),
        }


def get_plugin() -> DomainPlugin:
    """Factory entrypoint discovered by DomainRegistry."""
    return HSADomainPlugin()
