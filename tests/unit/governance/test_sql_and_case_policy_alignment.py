"""Unit tests for SQLASTSecurityAuditor and legal case_isolation policy alignment."""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from app.api.egress.contracts import Audience
from app.core.context.context import principal_context
from app.core.governance.policy_engine import GovernancePolicy, RolePolicy, SQLPolicy
from app.core.governance.principal import Principal
from app.skills.security import SecurityViolationError
from domains.hsa.skills.sql.sql_ast_security_auditor import SQLASTSecurityAuditor
from domains.legal.security.case_isolation import LegalEthicalWallError, verify_case_access


def _make_policy(allowed_tables: frozenset[str]) -> GovernancePolicy:
    return GovernancePolicy(
        roles={"junior": RolePolicy()},
        sql=SQLPolicy(allowed_tables=allowed_tables, enforce_tenant_isolation=True),
    )


def test_forbidden_ddl_remains_hard_blocked_even_when_policy_allows_table(monkeypatch):
    monkeypatch.setattr(
        "app.core.governance.policy_engine.get_governance_policy",
        lambda: _make_policy(frozenset({"dwd_settlement"})),
    )
    expr = SQLASTSecurityAuditor.parse_ast("DROP TABLE dwd_settlement")
    with pytest.raises(SecurityViolationError):
        SQLASTSecurityAuditor.audit_disallowed_nodes(expr)


def test_audit_table_whitelist_enforces_non_empty_policy_allowed_tables(monkeypatch):
    monkeypatch.setattr(
        "app.core.governance.policy_engine.get_governance_policy",
        lambda: _make_policy(frozenset({"dwd_settlement"})),
    )

    allowed_expr = SQLASTSecurityAuditor.parse_ast("SELECT * FROM dwd_settlement")
    SQLASTSecurityAuditor.audit_table_whitelist(allowed_expr)

    blocked_expr = SQLASTSecurityAuditor.parse_ast("SELECT * FROM fqz_unapproved_table")
    with pytest.raises(SecurityViolationError):
        SQLASTSecurityAuditor.audit_table_whitelist(blocked_expr)


def test_audit_table_whitelist_preserves_schema_registry_when_policy_empty(monkeypatch):
    monkeypatch.setattr(
        "app.core.governance.policy_engine.get_governance_policy",
        lambda: _make_policy(frozenset()),
    )
    monkeypatch.setattr(
        "domains.hsa.skills.sql.sql_ast_security_auditor.schema_registry",
        SimpleNamespace(
            get_forbidden_table_names=lambda: ["fqz_forbidden"],
            get_valid_prefixes=lambda: ["fqz_"],
        ),
    )

    valid_expr = SQLASTSecurityAuditor.parse_ast("SELECT * FROM fqz_valid_table")
    SQLASTSecurityAuditor.audit_table_whitelist(valid_expr)

    hallucinated_expr = SQLASTSecurityAuditor.parse_ast("SELECT * FROM dwd_settlement")
    with pytest.raises(SecurityViolationError):
        SQLASTSecurityAuditor.audit_table_whitelist(hallucinated_expr)


class _StubCaseStore:
    def __init__(self, owner_tenant: str, owner_user: str) -> None:
        self.owner_tenant = owner_tenant
        self.owner_user = owner_user
        self.calls: list[tuple[str, str | None, str | None]] = []

    def has_session(self, session_id: str) -> bool:
        return session_id == "case_1"

    def get_session(
        self,
        session_id: str,
        *,
        tenant_id: str | None = None,
        user_id: str | None = None,
    ):
        self.calls.append((session_id, tenant_id, user_id))
        if tenant_id == self.owner_tenant and user_id == self.owner_user:
            return {"session_id": session_id}
        return None


def test_verify_case_access_defaults_from_principal_context():
    store = _StubCaseStore(owner_tenant="firm_a", owner_user="lawyer_1")

    token_ok = principal_context.set(
        Principal("lawyer_1", "junior", "firm_a", Audience.END_USER, "jwt")
    )
    try:
        verify_case_access("case_1", store=store)
        assert store.calls[-1] == ("case_1", "firm_a", "lawyer_1")
    finally:
        principal_context.reset(token_ok)

    token_bad = principal_context.set(
        Principal("lawyer_2", "junior", "firm_b", Audience.END_USER, "jwt")
    )
    try:
        with pytest.raises(LegalEthicalWallError):
            verify_case_access("case_1", store=store)
        assert store.calls[-1] == ("case_1", "firm_b", "lawyer_2")
    finally:
        principal_context.reset(token_bad)


def test_verify_case_access_without_principal_context_preserves_none():
    assert principal_context.get() is None
    store = _StubCaseStore(owner_tenant="firm_a", owner_user="lawyer_1")
    with pytest.raises(LegalEthicalWallError):
        verify_case_access("case_1", store=store)
    assert store.calls[-1] == ("case_1", None, None)
