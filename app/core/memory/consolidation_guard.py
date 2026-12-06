"""
app.core.memory.consolidation_guard
===================================
Unified neuro-symbolic anti-poisoning gate for knowledge consolidation and cache recall.
Blocks empty SQL, ephemeral temp tables (`fqz_temp_*`), DDL/DML/syntax injection,
and logically contradictory WHERE clauses before persistence or cache reuse.
"""

from __future__ import annotations

import re
from typing import Optional, Tuple

TEMP_TABLE_RE = re.compile(r"\bfqz_temp_[a-zA-Z0-9_]+\b", re.IGNORECASE)


def validate_sql_for_consolidation(sql: str) -> Tuple[bool, Optional[str]]:
    """Validate SQL safety and reusability via sqlglot AST and contradiction detection."""
    raw = str(sql or "").strip()
    if not raw:
        return False, "EMPTY_SQL"
    if TEMP_TABLE_RE.search(raw):
        return False, "EPHEMERAL_TEMP_TABLE"

    try:
        from cores.domains.protocols import SQLSecurityGatewayProtocol, resolve_typed_service

        gateway = resolve_typed_service("sql_security_gateway", SQLSecurityGatewayProtocol)
        if gateway is None:
            return False, "SQL_GUARD_NOT_REGISTERED"

        clean_sql = gateway.clean_and_check_injection(raw)
        expression = gateway.parse_ast(clean_sql)
        gateway.audit_disallowed_nodes(expression)
        if any(tbl.startswith("fqz_temp_") for tbl in gateway.extract_tables(expression)):
            return False, "EPHEMERAL_TEMP_TABLE"
    except Exception as exc:
        return False, f"AST_SECURITY_REJECTED:{exc}"

    from app.core.guardrails.contradiction_detector import ContradictionDetector

    violation = ContradictionDetector.detect(clean_sql)
    if violation:
        return False, f"LOGICAL_CONTRADICTION:{violation.column}"
    return True, None


def is_sql_safe_for_consolidation(sql: str) -> bool:
    """Boolean convenience wrapper around validate_sql_for_consolidation."""
    ok, _ = validate_sql_for_consolidation(sql)
    return ok
