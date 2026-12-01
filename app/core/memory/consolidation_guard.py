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
        from app.skills.sql.sql_ast_security_auditor import SQLASTSecurityAuditor
        from app.skills.sql.sql_injection_guard import SQLInjectionGuard

        clean_sql = SQLInjectionGuard.clean_and_check_injection(raw)
        expression = SQLASTSecurityAuditor.parse_ast(clean_sql)
        SQLASTSecurityAuditor.audit_disallowed_nodes(expression)
        if any(tbl.startswith("fqz_temp_") for tbl in SQLASTSecurityAuditor.extract_tables(expression)):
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
