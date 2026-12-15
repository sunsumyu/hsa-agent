"""Unit tests for PermissionManager read/write scopes and runtime tool guard."""

import pytest

from app.api.egress.contracts import Audience
from app.core.context.context import principal_context
from app.core.governance.principal import Principal
from app.core.permission_manager import PermissionDeniedError, PermissionManager


def test_role_scope_and_tool_enforcement():
    pm = PermissionManager()
    token = principal_context.set(Principal("u1", "junior", "t1", Audience.END_USER, "jwt"))
    try:
        assert pm.is_scope_allowed("schema", mode="read") is True
        assert pm.is_scope_allowed("clickhouse_readonly", mode="read") is False
        assert pm.is_scope_allowed("audit_notes", mode="write") is True
        assert pm.is_scope_allowed("prompt_versions", mode="write") is False

        assert pm.is_tool_allowed("u1", "list_tables") is True
        assert pm.is_tool_allowed("u1", "execute_audit_sql") is False

        pm.assert_tool_allowed("list_tables")
        with pytest.raises(PermissionDeniedError):
            pm.assert_tool_allowed("execute_audit_sql")
    finally:
        principal_context.reset(token)


def test_admin_wildcard_allows_all_scopes_and_tools():
    pm = PermissionManager()
    token = principal_context.set(Principal("admin1", "admin", "t1", Audience.ADMIN, "jwt"))
    try:
        assert pm.is_scope_allowed("any_arbitrary_scope", mode="read") is True
        assert pm.is_scope_allowed("any_arbitrary_scope", mode="write") is True
        assert pm.is_tool_allowed("admin1", "execute_audit_sql") is True
        assert pm.is_tool_allowed("admin1", "completely_custom_tool") is True
        pm.assert_tool_allowed("completely_custom_tool")
    finally:
        principal_context.reset(token)


def test_invalid_scope_mode_returns_false():
    pm = PermissionManager()
    token = principal_context.set(Principal("admin1", "admin", "t1", Audience.ADMIN, "jwt"))
    try:
        assert pm.is_scope_allowed("schema", mode="delete") is False
    finally:
        principal_context.reset(token)


def test_fallback_when_principal_context_is_none():
    pm = PermissionManager()
    assert principal_context.get() is None

    # Default fallback uses get_user_role(user_id) -> junior for "jr_user", senior for "default"
    assert pm.is_tool_allowed("jr_user", "execute_audit_sql") is False
    assert pm.is_tool_allowed("senior_user", "execute_audit_sql") is True
    assert pm.is_tool_allowed("admin_user", "any_tool") is True

    # Scope check without principal falls back to default_role (senior)
    assert pm.is_scope_allowed("clickhouse_readonly", mode="read") is True
    assert pm.is_scope_allowed("prompt_versions", mode="write") is False

    # assert_tool_allowed with explicit user_id falls back to get_user_role(user_id)
    with pytest.raises(PermissionDeniedError):
        pm.assert_tool_allowed("execute_audit_sql", user_id="jr_user")
    pm.assert_tool_allowed("execute_audit_sql", user_id="senior_user")
