"""
app/skills/security.py
======================
[V71.0 / SPEC-227 / Matt Pocock Deep Module] 生产级 SQL 安全哨兵门面 (SQLGuardian)

作为统一门面串联：
1. 语法预检与防注入: SQLInjectionGuard
2. 架构接缝与字段知识图谱纠错: SchemaGrounder, FieldKnowledgeGraph
3. 静态 AST 深度安全审计: SQLASTSecurityAuditor
4. ClickHouse 方言陷阱自愈: ClickHouseDialectHealer
5. 字段物理真理对撞: validate_column_and_function_existence
6. 代价与分区裁剪审计: audit_expression_complexity
"""

from __future__ import annotations
import re
from typing import List, Optional
from sqlglot import exp
from loguru import logger

from app.core.registry.schema_registry import schema_registry


class SecurityViolationError(Exception):
    """物理安全或算力限制违规异常"""
    pass


class SQLComplexityError(SecurityViolationError):
    """查询代价过高导致的拦截异常"""
    pass


class SQLGuardian:
    """生产级 SQL 安全哨兵门面：执行语义级别的物理拦截。"""

    FORBIDDEN_KEYWORDS = [
        "DROP", "TRUNCATE", "DELETE", "UPDATE", "ALTER",
        "GRANT", "REVOKE", "REPLACE", "INSERT", "CREATE",
        "RENAME", "SYSTEM", "KILL"
    ]

    @classmethod
    def validate_sql(
        cls,
        sql: str,
        tenant_id: Optional[str] = None,
        expected_table: Optional[str] = None,
    ) -> str:
        """[V173.0] 11 步神经符号 SQL 安全审查流水线，校验并改写为可执行 ClickHouse SQL。

        流水线顺序：1)防注入预检 -> 2)SchemaGrounder表名地面化 -> 3)FieldKG字段纠错
        -> 4)AST解析与恒假矛盾拦截 -> 5)表白名单与场景表对撞 -> 6)DDL/DML节点拦截
        -> 7)ClickHouse方言陷阱自愈 -> 8)字段/函数物理存在性校验 -> 9)查询代价审计
        -> 10)表名大小写对齐 -> 11)统筹区租户逻辑隔离注入（`aaa027`）。
        """
        from cores.domains.protocols import SQLSecurityGatewayProtocol, resolve_typed_service

        gateway = resolve_typed_service("sql_security_gateway", SQLSecurityGatewayProtocol)
        if gateway is None:
            raise SecurityViolationError("SQL security gateway is not registered (enable 'hsa' domain).")

        # 1. 语法预检、字面量规整与防注入校验 (NoSQL & 堆叠分号拦截)
        clean_sql = gateway.clean_and_check_injection(sql)

        # 2. 确定性架构接缝修复 (Deterministic Schema Seam via SchemaGrounder)
        from app.core.tool_engine.grounder import SchemaGrounder
        clean_sql, _, _ = SchemaGrounder.ground_sql(clean_sql)

        # 3. 字段知识图谱纠错
        try:
            from app.core.container import ServiceProvider

            field_kg = ServiceProvider.try_resolve("field_kg")
            if field_kg is not None:
                clean_sql, kg_warnings = field_kg.sanitize_sql(clean_sql)
                if kg_warnings:
                    logger.warning(
                        f"[SQLGuardian+FieldKG] 字段自动纠错 ({len(kg_warnings)} 处): {'; '.join(kg_warnings)}"
                    )
        except Exception as kg_err:
            logger.debug(f"[SQLGuardian] FieldKG 不可用，跳过字段纠错: {kg_err}")

        # 4. AST 语法树解析与恒假语义拦截
        expression = gateway.parse_ast(clean_sql)
        gateway.audit_contradiction(clean_sql)

        # 5. 表名白名单与场景表映射校验
        gateway.audit_table_whitelist(expression)
        gateway.audit_expected_table(expression, expected_table=expected_table)

        # 6. 非法操作指令与深层 DDL/DML 节点拦截
        gateway.audit_disallowed_nodes(expression)

        # 7. 方言物理陷阱自动修复 (ClickHouseDialectHealer)
        expression = cls._refine_sql_traps(expression)

        # 8. 严格字段与函数物理真理对撞
        cls._validate_column_existence(expression)

        # 9. 代价与算力审计
        cls._audit_expression_complexity(expression)

        # 10. ClickHouse 物理表名大小写自动对齐
        gateway.align_table_case(expression)

        # 11. 行政区划统筹区逻辑隔离注入
        expression = gateway.inject_tenant_isolation(expression, tenant_id=tenant_id)

        return expression.sql(dialect="clickhouse")

    @staticmethod
    def _extract_tables_from_ast(expression: exp.Expression) -> List[str]:
        from cores.domains.protocols import SQLSecurityGatewayProtocol, resolve_typed_service

        gateway = resolve_typed_service("sql_security_gateway", SQLSecurityGatewayProtocol)
        if gateway is None:
            raise SecurityViolationError("SQL security gateway is not registered.")
        return gateway.extract_tables(expression)

    @staticmethod
    def _inject_tenant_isolation(expression: exp.Expression, tenant_id: str) -> exp.Expression:
        from cores.domains.protocols import SQLSecurityGatewayProtocol, resolve_typed_service

        gateway = resolve_typed_service("sql_security_gateway", SQLSecurityGatewayProtocol)
        if gateway is None:
            raise SecurityViolationError("SQL security gateway is not registered.")
        return gateway.inject_tenant_isolation(expression, tenant_id)

    @staticmethod
    def _validate_column_existence(expression: exp.Expression) -> None:
        from cores.domains.protocols import SQLSecurityGatewayProtocol, resolve_typed_service

        gateway = resolve_typed_service("sql_security_gateway", SQLSecurityGatewayProtocol)
        if gateway is not None:
            gateway.validate_columns(expression)

    @staticmethod
    def _suggest_field(hallucinated: str) -> str:
        from cores.domains.protocols import SQLSecurityGatewayProtocol, resolve_typed_service

        gateway = resolve_typed_service("sql_security_gateway", SQLSecurityGatewayProtocol)
        return gateway.suggest_field(hallucinated) if gateway is not None else ""

    @staticmethod
    def _refine_sql_traps(expression: exp.Expression) -> exp.Expression:
        from cores.domains.protocols import SQLSecurityGatewayProtocol, resolve_typed_service

        gateway = resolve_typed_service("sql_security_gateway", SQLSecurityGatewayProtocol)
        return gateway.heal_expression(expression) if gateway is not None else expression

    @staticmethod
    def _audit_expression_complexity(expression: exp.Expression) -> None:
        from cores.domains.protocols import SQLSecurityGatewayProtocol, resolve_typed_service

        gateway = resolve_typed_service("sql_security_gateway", SQLSecurityGatewayProtocol)
        if gateway is not None:
            gateway.audit_complexity(expression)

    @staticmethod
    def inject_settings(sql: str) -> str:
        """为 SQL 尾部注入 ClickHouse 只读配额参数（max_execution_time、max_memory_usage、readonly=1）。"""
        sql = sql.strip().rstrip(";")
        max_time = schema_registry.get_max_execution_time()
        max_mem = schema_registry.get_max_memory_usage()
        quota_settings = (
            f"SETTINGS max_execution_time={max_time}, "
            f"max_memory_usage={max_mem}, readonly=1"
        )
        if "SETTINGS" not in sql.upper():
            return f"{sql}\n{quota_settings}"
        return sql

    @staticmethod
    def ensure_limit(sql: str, default_limit: int = 500) -> str:
        """若查询未显式包含 LIMIT，则自动在 SETTINGS 之前补入默认条数上限防止全表内存爆炸。"""
        if "LIMIT" in sql.upper():
            return sql
        settings_match = re.search(r'\bSETTINGS\b', sql, re.IGNORECASE)
        if settings_match:
            idx = settings_match.start()
            return f"{sql[:idx].rstrip()} LIMIT {default_limit} {sql[idx:]}"
        return f"{sql.strip().rstrip(';')} LIMIT {default_limit}"

    @staticmethod
    def check_result_reasonableness(sql: str, results: list, tasks: list) -> bool:
        """拦截包含 JOIN 但缺失 ON/USING/CROSS 关联条件的潜在笛卡尔积高危查询。"""
        sql_u = sql.upper()
        if "JOIN" in sql_u and not any(k in sql_u for k in [" ON ", " USING ", " CROSS "]):
            raise SQLComplexityError("🚨 物理防御拦截：SQL 包含 JOIN 但未发现关联条件，疑似存在笛卡尔积风险。")
        return True

    @staticmethod
    def validate_business_logic(rows: list) -> bool:
        """医保账务物理合理性兜底校验：拦截基金支出显著超总费用（>1.01 倍）或负总金额异常行。"""
        if not rows:
            return True
        for row in rows:
            if isinstance(row, dict):
                medfee = float(row.get("medfee_sumamt", row.get("amount", 0)) or 0)
                fund = float(row.get("fund_pay_sumamt", row.get("fund_pay", 0)) or 0)
                if medfee > 0 and fund > medfee * 1.01:
                    return False
                if medfee < -0.01:
                    return False
        return True
