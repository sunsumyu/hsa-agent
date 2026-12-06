"""
domains/hsa/skills/sql/sql_security_gateway.py
==============================================
Cohesive facade unifying SQL injection guard, AST security auditor,
ClickHouse dialect/error healing, schema truth validation, and complexity audit.
Implements ``cores.domains.protocols.SQLSecurityGatewayProtocol``.
"""

from __future__ import annotations

from typing import Any, Awaitable, Callable, Dict, List, Optional, Tuple


class HSASQLSecurityGateway:
    """Single cohesive gateway for HSA neuro-symbolic SQL governance."""

    def clean_and_check_injection(self, sql: str) -> str:
        from domains.hsa.skills.sql.sql_ast_security_auditor import SQLInjectionGuard

        return SQLInjectionGuard.clean_and_check_injection(sql)

    def parse_ast(self, sql: str) -> Any:
        from domains.hsa.skills.sql.sql_ast_security_auditor import SQLASTSecurityAuditor

        return SQLASTSecurityAuditor.parse_ast(sql)

    def audit_contradiction(self, sql: str) -> None:
        from domains.hsa.skills.sql.sql_ast_security_auditor import SQLASTSecurityAuditor

        SQLASTSecurityAuditor.audit_contradiction(sql)

    def audit_table_whitelist(self, expression: Any) -> None:
        from domains.hsa.skills.sql.sql_ast_security_auditor import SQLASTSecurityAuditor

        SQLASTSecurityAuditor.audit_table_whitelist(expression)

    def audit_expected_table(self, expression: Any, expected_table: Optional[str] = None) -> None:
        from domains.hsa.skills.sql.sql_ast_security_auditor import SQLASTSecurityAuditor

        SQLASTSecurityAuditor.audit_expected_table(expression, expected_table=expected_table)

    def audit_disallowed_nodes(self, expression: Any) -> None:
        from domains.hsa.skills.sql.sql_ast_security_auditor import SQLASTSecurityAuditor

        SQLASTSecurityAuditor.audit_disallowed_nodes(expression)

    def extract_tables(self, expression: Any) -> List[str]:
        from domains.hsa.skills.sql.sql_ast_security_auditor import SQLASTSecurityAuditor

        return SQLASTSecurityAuditor.extract_tables(expression)

    def align_table_case(self, expression: Any) -> None:
        from domains.hsa.skills.sql.sql_ast_security_auditor import SQLASTSecurityAuditor

        SQLASTSecurityAuditor.align_table_case(expression)

    def inject_tenant_isolation(self, expression: Any, tenant_id: Optional[str]) -> Any:
        from domains.hsa.skills.sql.sql_ast_security_auditor import SQLASTSecurityAuditor

        return SQLASTSecurityAuditor.inject_tenant_isolation(expression, tenant_id=tenant_id)

    def validate_columns(self, expression: Any) -> None:
        from domains.hsa.skills.schema.schema_truth_validator import validate_column_and_function_existence

        validate_column_and_function_existence(expression)

    def suggest_field(self, hallucinated: str) -> str:
        from domains.hsa.skills.schema.schema_truth_validator import suggest_field_replacement

        return suggest_field_replacement(hallucinated)

    def audit_complexity(self, expression: Any) -> None:
        from domains.hsa.skills.sql.sql_ast_security_auditor import audit_expression_complexity

        audit_expression_complexity(expression)

    def heal_dialect(self, sql: str) -> str:
        from domains.hsa.protocol.clickhouse_healer import ClickHouseDialectHealer

        return ClickHouseDialectHealer.heal(sql)

    def heal_expression(self, expression: Any) -> Any:
        from domains.hsa.protocol.clickhouse_healer import ClickHouseDialectHealer

        return ClickHouseDialectHealer.heal_expression(expression)

    async def execute_with_auto_heal(
        self, query_fn: Callable[[str], Awaitable[List[Dict[str, Any]]]], sql: str
    ) -> Tuple[List[Dict[str, Any]], str]:
        from domains.hsa.protocol.clickhouse_error_healer import execute_with_auto_heal

        return await execute_with_auto_heal(query_fn, sql)


sql_security_gateway = HSASQLSecurityGateway()
