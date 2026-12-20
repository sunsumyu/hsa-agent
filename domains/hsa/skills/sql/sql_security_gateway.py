"""
domains/hsa/skills/sql/sql_security_gateway.py
==============================================
Cohesive facade unifying SQL injection guard, AST security auditor,
ClickHouse dialect/error healing, schema truth validation, and complexity audit.
Implements ``cores.domains.protocols.SQLSecurityGatewayProtocol``.
"""

from __future__ import annotations

import hashlib
import logging
from typing import Any, Awaitable, Callable, Dict, List, Optional, Tuple

logger = logging.getLogger(__name__)


def _safe_record_sql_exec(
    *,
    action: str,
    outcome: str,
    sql: str,
    sql_hash: str,
    params_extra: Optional[Dict[str, Any]] = None,
    result_extra: Optional[Dict[str, Any]] = None,
) -> None:
    """Safely record sql_exec event without breaking SQL governance or execution."""
    try:
        from app.core.governance.policy_engine import get_governance_policy

        if not get_governance_policy().audit.enabled:
            return

        from app.core.context.context import principal_context
        from app.core.governance.audit_trail import get_audit_trail

        principal = principal_context.get()
        params = {"sql_hash": sql_hash}
        if params_extra:
            params.update(params_extra)
        pointer = {"sql_hash": sql_hash, "stage": action}
        if result_extra:
            pointer.update(result_extra)

        get_audit_trail().record(
            event_type="sql_exec",
            principal_id=getattr(principal, "user_id", "anonymous") if principal else "anonymous",
            role=getattr(principal, "role", "junior") if principal else "junior",
            tenant_id=getattr(principal, "tenant_id", None) if principal else None,
            action=action,
            outcome=outcome,
            input_summary=sql,
            params_sanitized=params,
            result_pointer=pointer,
        )
    except Exception as exc:
        logger.warning("Failed to record sql_exec audit: %s", exc)


class HSASQLSecurityGateway:
    """Single cohesive gateway for HSA neuro-symbolic SQL governance."""

    def clean_and_check_injection(self, sql: str) -> str:
        from domains.hsa.skills.sql.sql_ast_security_auditor import SQLInjectionGuard

        return SQLInjectionGuard.clean_and_check_injection(sql)

    def parse_ast(self, sql: str) -> Any:
        from domains.hsa.skills.sql.sql_ast_security_auditor import SQLASTSecurityAuditor

        sql_hash = hashlib.sha256(sql.encode("utf-8", errors="replace")).hexdigest()
        try:
            expr = SQLASTSecurityAuditor.parse_ast(sql)
        except Exception as exc:
            _safe_record_sql_exec(
                action="parse_ast",
                outcome="blocked",
                sql=sql,
                sql_hash=sql_hash,
                params_extra={"error": str(exc)},
            )
            raise
        _safe_record_sql_exec(
            action="parse_ast",
            outcome="ok",
            sql=sql,
            sql_hash=sql_hash,
        )
        return expr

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
        from app.core.governance.circuit_breaker import get_circuit_breakers
        from app.skills.security import SecurityViolationError
        from domains.hsa.protocol.clickhouse_error_healer import execute_with_auto_heal

        breakers = get_circuit_breakers()
        breakers.before_call("clickhouse_sql")

        sql_hash = hashlib.sha256(sql.encode("utf-8", errors="replace")).hexdigest()
        try:
            rows, healed_sql = await execute_with_auto_heal(query_fn, sql)
        except SecurityViolationError as exc:
            _safe_record_sql_exec(
                action="execute_with_auto_heal",
                outcome="blocked",
                sql=sql,
                sql_hash=sql_hash,
                params_extra={"error": str(exc)},
            )
            raise
        except Exception as exc:
            breakers.record_failure("clickhouse_sql")
            _safe_record_sql_exec(
                action="execute_with_auto_heal",
                outcome="error",
                sql=sql,
                sql_hash=sql_hash,
                params_extra={"error": str(exc)},
            )
            raise
        breakers.record_success("clickhouse_sql")
        healed_hash = hashlib.sha256(healed_sql.encode("utf-8", errors="replace")).hexdigest()
        _safe_record_sql_exec(
            action="execute_with_auto_heal",
            outcome="ok",
            sql=healed_sql,
            sql_hash=healed_hash,
            params_extra={"raw_sql_hash": sql_hash, "row_count": len(rows)},
            result_extra={"row_count": len(rows)},
        )
        return rows, healed_sql


sql_security_gateway = HSASQLSecurityGateway()
