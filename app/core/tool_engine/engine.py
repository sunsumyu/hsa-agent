"""
app/core/tool_engine/engine.py
==============================
[V200.0] 统一工具协议执行引擎深度模块 (Unified ToolEngine Deep Module)。

符合 codebase-design 深度模块原则：
- 极小表面积 (Small Interface): 仅暴露 get_definitions 与 execute。
- 极大实现深度 (Deep Implementation):
  1. Pydantic 强类型入参前置校验；
  2. AST 模式地面化 (SchemaGrounder: 自动映射别名与数仓表)；
  3. 物理安全校验与行政隔离 (SQLGuardian)；
  4. 数据库错误自动自愈 (Code 6 / Code 215)；
  5. 结构化对象安全采样与指纹生成 (ToolEvidenceExtractor 集成)；
  6. 封闭式异常收敛，向模型反思层产出结构化精确提示 (Structured Hints)。
"""

from __future__ import annotations

import hashlib
import json
import re
import time
from typing import Any, Dict, List, Optional, Tuple, Type, Union
from loguru import logger
from pydantic import BaseModel, ValidationError

from app.core.tool_engine.models import (
    ExecuteAuditSqlInput,
    AuditMedicalRuleInput,
    RunAnomalyDetectionInput,
    SubmitAuditPlanInput,
    ToolCallRequest,
    ToolResult,
)
from app.core.tool_engine.grounder import SchemaGrounder
from app.core.tool_engine.adapters import (
    IDbExecutionAdapter,
    ClickHouseAdapter,
    OpenAIToolAdapter,
    MCPToolAdapter,
)
from app.skills.security import SQLGuardian, SecurityViolationError
from app.core.registry.schema_registry import schema_registry


class ToolEngine:
    """
    深度工具引擎 (Deep Tool Engine)。
    对调用方完全屏蔽底层参数校验、语法修复、物理适配与数据采样的复杂性。
    """

    def __init__(self, db_adapter: Optional[IDbExecutionAdapter] = None):
        """初始化工具引擎并注册标准化工具入参契约，支持注入 `FakeDbAdapter` 进行离线单测。"""
        # 接收外部注入的适配器（默认 ClickHouseAdapter，测试时使用 FakeDbAdapter）
        self.db_adapter: IDbExecutionAdapter = db_adapter or ClickHouseAdapter()
        
        # 工具注册表：工具名 -> (Pydantic入参类, 工具中文描述)
        self._registry: Dict[str, Tuple[Type[BaseModel], str]] = {
            "execute_audit_sql": (
                ExecuteAuditSqlInput,
                "执行 ClickHouse 物理审计 SQL 查询。支持复杂关联统计与明细分析。"
            ),
            "audit_medical_rule": (
                AuditMedicalRuleInput,
                "调用预定义的医保审计专家规则引擎进行确定性排查。"
            ),
            "run_anomaly_detection": (
                RunAnomalyDetectionInput,
                "执行针对医保流水数据的多维统计与离群点异常检测算法。"
            ),
            "submit_audit_plan": (
                SubmitAuditPlanInput,
                "提交规划器的解耦审计任务动作列表与方法论推理。"
            ),
        }

    # ── 1. 公共接口 (Small Public Interface) ───────────────────────────────────

    def register_handler(
        self,
        tool_name: str,
        schema_cls: Type[BaseModel],
        handler: Any,
        description: str = "",
    ) -> None:
        """动态注册插件化工具契约与执行处理器（OCP 扩展接缝）。"""
        if not hasattr(self, "_custom_handlers"):
            self._custom_handlers: Dict[str, Any] = {}
        self._registry[tool_name] = (schema_cls, description or f"Plugin tool: {tool_name}")
        self._custom_handlers[tool_name] = handler

    def get_definitions(self, dialect: str = "openai", role: str = "all") -> List[Dict[str, Any]]:
        """
        获取当前角色有权访问的标准化工具契约。
        支持 dialect="openai" (Function Calling) 或 dialect="mcp" (Anthropic MCP)。
        """
        results = []
        for name, (model_cls, desc) in self._registry.items():
            if role == "planner" and name != "submit_audit_plan":
                continue
            if role == "coder" and name == "submit_audit_plan":
                continue

            if dialect.lower() == "mcp":
                results.append(MCPToolAdapter.to_mcp_tool(name, desc, model_cls))
            else:
                results.append(OpenAIToolAdapter.to_function_def(name, desc, model_cls))
        return results

    @staticmethod
    def _emit_telemetry(res: ToolResult, latency_ms: float, healed: bool = False) -> ToolResult:
        """向运行时遥测环记录单次工具调用的延迟、首试成功率、自愈标志与错误类型。"""
        from app.core.evaluation.models import ToolCallTrace
        from app.core.evaluation.telemetry import record_active_tool_call

        record_active_tool_call(
            ToolCallTrace(
                tool_name=res.tool_name,
                first_attempt_succeeded=(res.is_success and not healed),
                final_succeeded=res.is_success,
                healed=healed,
                error_type=res.error_type,
                latency_ms=round(latency_ms, 2),
            )
        )
        return res

    @staticmethod
    def _normalize_request(tool_call: Union[ToolCallRequest, Dict[str, Any]]) -> ToolCallRequest:
        if not isinstance(tool_call, dict):
            return tool_call
        req_id = tool_call.get("id") or tool_call.get("call_id") or "call_unknown"
        name = tool_call.get("name") or tool_call.get("tool_name") or ""
        args = tool_call.get("args") or tool_call.get("arguments") or {}
        if isinstance(args, str):
            try:
                args = json.loads(args)
            except Exception:
                args = {"sql": args}
        return ToolCallRequest(call_id=req_id, tool_name=name, arguments=args)

    async def _dispatch_tool(
        self,
        name: str,
        call_id: str,
        validated_args: BaseModel,
        ctx: Dict[str, Any],
    ) -> Tuple[ToolResult, bool]:
        custom = getattr(self, "_custom_handlers", {}).get(name)
        if custom is not None:
            import inspect

            out = custom(call_id, validated_args, ctx)
            return (await out if inspect.isawaitable(out) else out), False
        if name == "execute_audit_sql":
            return await self._execute_sql_with_heal_flag(call_id, validated_args, ctx)
        if name == "submit_audit_plan":
            return self._handle_submit_plan(call_id, validated_args), False
        if name == "audit_medical_rule":
            return await self._execute_rule(call_id, validated_args, ctx), False
        return (
            ToolResult(
                call_id=call_id,
                tool_name=name,
                is_success=False,
                error_type="UNIMPLEMENTED",
                error_message=f"工具 `{name}` 的执行逻辑正在接入中",
            ),
            False,
        )

    async def execute(
        self,
        tool_call: Union[ToolCallRequest, Dict[str, Any]],
        context: Optional[Dict[str, Any]] = None,
    ) -> ToolResult:
        """执行工具调用，100% 返回确定性 ToolResult（含参数校验、防死循环与遥测）。"""
        t0 = time.perf_counter()
        ctx = context or {}
        request = self._normalize_request(tool_call)
        name = request.tool_name

        if name not in self._registry:
            res = ToolResult(
                call_id=request.call_id,
                tool_name=name,
                is_success=False,
                error_type="UNKNOWN_TOOL",
                error_message=f"未识别的工具名称: `{name}`",
                structured_hints=[f"可用工具包括: {list(self._registry.keys())}"],
            )
            return self._emit_telemetry(res, (time.perf_counter() - t0) * 1000.0)

        model_cls, _ = self._registry[name]
        try:
            validated_args = model_cls(**request.arguments)
        except ValidationError as ve:
            error_details = [f"{err['loc']}: {err['msg']}" for err in ve.errors()]
            logger.warning(f"🛡️ [ToolEngine] 工具入参契约校验失败: {error_details}")
            res = ToolResult(
                call_id=request.call_id,
                tool_name=name,
                is_success=False,
                error_type="VALIDATION_ERROR",
                error_message="工具入参不符合类型定义规范",
                structured_hints=error_details,
            )
            return self._emit_telemetry(res, (time.perf_counter() - t0) * 1000.0)

        from app.core.tool_engine.loop_detector import check_active_action_loop

        loop_reason = check_active_action_loop(name, request.arguments)
        if loop_reason:
            logger.warning(f"🔁 [ToolEngine] 检测到动作死循环/震荡 ({loop_reason})，提前熔断。")
            res = ToolResult(
                call_id=request.call_id,
                tool_name=name,
                is_success=False,
                error_type="ACTION_LOOP_DETECTED",
                error_message=f"检测到重复工具调用震荡 ({loop_reason})，已中止本次无效重试。",
                structured_hints=["请改变查询策略或直接基于已有证据汇总，勿重复调用相同工具与参数。"],
            )
            return self._emit_telemetry(res, (time.perf_counter() - t0) * 1000.0)

        res, healed = await self._dispatch_tool(name, request.call_id, validated_args, ctx)
        return self._emit_telemetry(res, (time.perf_counter() - t0) * 1000.0, healed=healed)

    # ── 2. 内部深度实现逻辑 (Deep Implementation) ──────────────────────────────

    def _validate_grounded_sql(
        self,
        call_id: str,
        grounded_sql: str,
        tenant_id: Any,
        expected_table: Any,
    ) -> Tuple[Optional[str], Optional[ToolResult]]:
        """执行 SQLGuardian 物理安全校验，失败时直接构造结构化 ToolResult。"""
        try:
            safe_sql = SQLGuardian.validate_sql(
                grounded_sql,
                tenant_id=tenant_id,
                expected_table=expected_table,
            )
            return safe_sql, None
        except SecurityViolationError as sve:
            logger.error(f"🛡️ [ToolEngine] SQLGuardian 拦截: {sve}")
            return None, ToolResult(
                call_id=call_id,
                tool_name="execute_audit_sql",
                is_success=False,
                error_type="SECURITY_VIOLATION",
                error_message=str(sve),
                structured_hints=[
                    SchemaGrounder.get_registered_tables_hint(),
                    "注意：所有表必须以合法的物理前缀 (如 fqz_) 开头并已在系统注册。",
                ],
            )
        except Exception as e:
            return None, ToolResult(
                call_id=call_id,
                tool_name="execute_audit_sql",
                is_success=False,
                error_type="SYNTAX_ERROR",
                error_message=f"SQL 语法或解析异常: {e}",
                structured_hints=["请检查 SQL 的语法闭合与括号配对。"],
            )

    def _build_sql_success_result(
        self,
        call_id: str,
        safe_sql: str,
        records: List[Any],
        ground_hints: List[str],
    ) -> ToolResult:
        """执行证据安全采样、内容指纹计算并封装成功态 ToolResult。"""
        from app.core.tool_engine.tool_evidence_extractor import ToolEvidenceExtractor

        total_count = len(records)
        ToolEvidenceExtractor(max_chars=12000).truncate_data(records)

        fp_src = f"{safe_sql}_{total_count}_{json.dumps(records[:3] if records else [], sort_keys=True, default=str)}"
        evidence_fp = hashlib.sha256(fp_src.encode("utf-8")).hexdigest()

        all_hints = list(ground_hints)
        if total_count == 0:
            all_hints.append("查询返回 0 条记录。若为核心审计排查，请核对过滤条件是否过于苛刻。")

        return ToolResult(
            call_id=call_id,
            tool_name="execute_audit_sql",
            is_success=True,
            data=records[:50],
            record_count=total_count,
            structured_hints=all_hints,
            evidence_fingerprint=evidence_fp,
            sql_executed=safe_sql,
        )

    async def _execute_sql(
        self,
        call_id: str,
        params: ExecuteAuditSqlInput,
        context: Dict[str, Any]
    ) -> ToolResult:
        """`_execute_sql_with_heal_flag` 的兼容包装方法，仅返回结构化 ToolResult。"""
        res, _ = await self._execute_sql_with_heal_flag(call_id, params, context)
        return res

    async def _execute_sql_with_heal_flag(
        self,
        call_id: str,
        params: ExecuteAuditSqlInput,
        context: Dict[str, Any],
    ) -> Tuple[ToolResult, bool]:
        """SQL 执行四步闭环：Schema 地面化 -> SQLGuardian 安全审计 -> 自动错误自愈执行 -> 证据采样指纹封装。

        Returns:
            `(ToolResult, healed)` 元组；`healed=True` 表示底层触发了 ClickHouse 错码自愈重写。
        """
        grounded_sql, _, ground_hints = SchemaGrounder.ground_sql(params.sql)
        safe_sql, error_res = self._validate_grounded_sql(
            call_id,
            grounded_sql,
            context.get("tenant_id"),
            context.get("expected_table"),
        )
        if error_res is not None or safe_sql is None:
            return error_res, False

        pre_heal_sql = safe_sql
        from cores.domains.protocols import SQLSecurityGatewayProtocol, resolve_typed_service

        gateway = resolve_typed_service("sql_security_gateway", SQLSecurityGatewayProtocol)
        try:
            if gateway is not None:
                records, safe_sql = await gateway.execute_with_auto_heal(self.db_adapter.query, safe_sql)
            else:
                records = await self.db_adapter.query(safe_sql)
        except Exception as exec_err:
            return (
                ToolResult(
                    call_id=call_id,
                    tool_name="execute_audit_sql",
                    is_success=False,
                    error_type="EXECUTION_ERROR",
                    error_message=str(exec_err),
                    sql_executed=safe_sql,
                ),
                False,
            )

        return self._build_sql_success_result(call_id, safe_sql, records, ground_hints), (safe_sql != pre_heal_sql)

    def _handle_submit_plan(self, call_id: str, params: SubmitAuditPlanInput) -> ToolResult:
        """处理结构化 Planner 规划提交动作，生成任务指纹用于链路可溯源校验。"""
        plan_dict = {
            "methodology": params.methodology,
            "tasks": params.tasks,
            "target_tables": params.target_tables
        }
        fp = hashlib.sha256(json.dumps(plan_dict, sort_keys=True).encode("utf-8")).hexdigest()
        return ToolResult(
            call_id=call_id,
            tool_name="submit_audit_plan",
            is_success=True,
            data=plan_dict,
            record_count=len(params.tasks),
            evidence_fingerprint=fp
        )

    async def _execute_rule(
        self,
        call_id: str,
        params: AuditMedicalRuleInput,
        context: Dict[str, Any]
    ) -> ToolResult:
        """调用预定义静态医保审计规则引擎执行确定性排查，返回截断后的前 50 条证据与总行数。"""
        from cores.domains.protocols import RuleEngineProtocol, resolve_typed_service

        audit_rule_engine = resolve_typed_service("rule_engine", RuleEngineProtocol)
        if audit_rule_engine is None:
            return ToolResult(
                call_id=call_id,
                tool_name="audit_medical_rule",
                is_success=False,
                error_type="DOMAIN_UNAVAILABLE",
                error_message="Rule engine is not registered (enable 'hsa' domain).",
            )
        try:
            res = await audit_rule_engine.execute_rule(params.rule_id, params.extra_filters or {})
            records = res if isinstance(res, list) else (res.get("data") if isinstance(res, dict) else [])
            return ToolResult(
                call_id=call_id,
                tool_name="audit_medical_rule",
                is_success=True,
                data=records[:50],
                record_count=len(records),
                evidence_fingerprint=hashlib.sha256(str(params.rule_id).encode()).hexdigest()
            )
        except Exception as e:
            return ToolResult(
                call_id=call_id,
                tool_name="audit_medical_rule",
                is_success=False,
                error_type="RULE_ERROR",
                error_message=str(e)
            )


# 单例导出
tool_engine = ToolEngine()
