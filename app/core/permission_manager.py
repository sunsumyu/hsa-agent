"""
app/core/permission_manager.py
==============================
[V150.0] 企业级权限管理中心 (RBAC/ABAC)

负责：
1. 角色能力定义：定义不同审计角色（JUNIOR, SENIOR, ADMIN）的可操作范围。
2. 算子访问控制：拦截未授权的工具调用。
3. 数据脱敏策略：根据用户级别决定是否下发原始明细。
"""

from enum import Enum
from typing import Any, FrozenSet, List, Optional, Set, Union
from loguru import logger

from app.core.context.context import principal_context
from app.core.governance.policy_engine import RolePolicy, get_governance_policy


class PermissionDeniedError(PermissionError):
    """Raised when an active Principal/role is denied tool or scope access."""

class AuditRole(Enum):
    JUNIOR = "junior"    # 初级稽核员：只能看常规报表，不能运行高危算法
    SENIOR = "senior"    # 高级稽核员：可运行所有算法，但不能直接写 SQL
    ADMIN  = "admin"     # 管理员：拥有全量权限，包括直接执行 SQL 修复数据

# 能力映射表
CAPABILITIES = {
    AuditRole.JUNIOR: {
        "list_tables", "get_table_schema", "lookup_medical_schema",
        "check_audit_governance", "search_expert_knowledge", "audit_medical_rule",
        "query_law_database", "query_knowledge_base",
        "write_audit_note", "read_all_audit_notes", "clear_audit_notes"
    },
    AuditRole.SENIOR: {
        "list_tables", "get_table_schema", "lookup_medical_schema",
        "check_audit_governance", "search_expert_knowledge", "audit_medical_rule",
        "query_law_database", "query_knowledge_base",
        "run_anomaly_detection", "run_sandboxed_python_analysis", "federated_graph_sideloader", "execute_audit_sql",
        "write_audit_note", "read_all_audit_notes", "clear_audit_notes"
    },
    AuditRole.ADMIN: {
        "*" # 全量权限通配符
    }
}

class PermissionManager:
    def __init__(self):
        # 默认使用 SENIOR 角色
        self.default_role = AuditRole.SENIOR

    def get_user_role(self, user_id: str) -> AuditRole:
        """模拟用户角色获取（实际应从数据库或 JWT 读取）"""
        if "admin" in user_id.lower(): return AuditRole.ADMIN
        if "jr" in user_id.lower(): return AuditRole.JUNIOR
        return self.default_role

    def _resolve_role_name(self, user_id: str = "default") -> str:
        principal = principal_context.get()
        if principal is not None and getattr(principal, "role", None):
            return str(principal.role).lower().strip()
        return self.get_user_role(user_id).value

    @staticmethod
    def _get_role_policy(role_name: str) -> Optional[RolePolicy]:
        try:
            return get_governance_policy().roles.get(role_name)
        except Exception:
            return None

    @staticmethod
    def _get_fallback_capabilities(role_name: str) -> Union[Set[str], FrozenSet[str]]:
        try:
            audit_role = AuditRole(role_name)
        except ValueError:
            return frozenset()
        return CAPABILITIES.get(audit_role, frozenset())

    @staticmethod
    def _record_permission_deny(
        *,
        action: str,
        role_name: str,
        summary: str,
        params: dict,
        result_pointer: dict,
        fallback_user_id: str = "anonymous",
    ) -> None:
        try:
            if not get_governance_policy().audit.enabled:
                return
            from app.core.governance.audit_trail import get_audit_trail

            principal = principal_context.get()
            principal_id = getattr(principal, "user_id", None) or fallback_user_id
            tenant_id = getattr(principal, "tenant_id", None)
            get_audit_trail().record(
                event_type="permission_deny",
                principal_id=principal_id,
                role=role_name,
                tenant_id=tenant_id,
                action=action,
                outcome="denied",
                input_summary=summary,
                params_sanitized=params,
                result_pointer=result_pointer,
            )
        except Exception as exc:
            logger.debug("[Permissions] Failed to record permission_deny audit event: {}", exc)

    def is_scope_allowed(self, scope: str, mode: str = "read") -> bool:
        """校验当前主体是否具备指定读写域权限"""
        mode_norm = mode.lower().strip()
        role_name = self._resolve_role_name("default")
        if mode_norm not in ("read", "write"):
            self._record_permission_deny(
                action=f"scope:{scope}:{mode_norm}",
                role_name=role_name,
                summary=f"Invalid scope mode '{mode_norm}' for '{scope}'",
                params={"scope": scope, "mode": mode_norm, "role": role_name},
                result_pointer={"denied_type": "scope", "scope": scope, "mode": mode_norm},
            )
            return False

        role_policy = self._get_role_policy(role_name)
        if role_policy is not None:
            scopes = role_policy.read_scope if mode_norm == "read" else role_policy.write_scope
            allowed = "*" in scopes or scope in scopes
        else:
            allowed = "*" in self._get_fallback_capabilities(role_name)

        if not allowed:
            self._record_permission_deny(
                action=f"scope:{scope}:{mode_norm}",
                role_name=role_name,
                summary=f"Scope '{scope}' ({mode_norm}) denied for role '{role_name}'",
                params={"scope": scope, "mode": mode_norm, "role": role_name},
                result_pointer={"denied_type": "scope", "scope": scope, "mode": mode_norm},
            )
        return allowed

    def is_tool_allowed(self, user_id: str, tool_name: str) -> bool:
        """校验用户是否有权调用指定工具"""
        role_name = self._resolve_role_name(user_id)
        role_policy = self._get_role_policy(role_name)
        allowed = role_policy.allowed_tools if role_policy is not None else self._get_fallback_capabilities(role_name)

        if "*" in allowed:
            return True
        return tool_name in allowed

    def assert_tool_allowed(self, tool_name: str, user_id: str = "default") -> None:
        """执行期二次校验：未授权时抛出 PermissionDeniedError"""
        if not self.is_tool_allowed(user_id, tool_name):
            role_name = self._resolve_role_name(user_id)
            self._record_permission_deny(
                action=f"tool:{tool_name}",
                role_name=role_name,
                summary=f"Tool '{tool_name}' denied for role '{role_name}'",
                params={"tool_name": tool_name, "user_id": user_id, "role": role_name},
                result_pointer={"denied_type": "tool", "tool_name": tool_name},
                fallback_user_id=user_id,
            )
            raise PermissionDeniedError(
                f"Role '{role_name}' is not permitted to invoke tool '{tool_name}'"
            )

    def filter_skills(self, user_id: str, all_skills: List[Any]) -> List[Any]:
        """为特定用户过滤可用的工具列表"""
        filtered = [s for s in all_skills if self.is_tool_allowed(user_id, s.name)]
        if len(filtered) < len(all_skills):
            logger.info(f"🛡️ [Permissions] 为用户 {user_id} 过滤了 {len(all_skills) - len(filtered)} 个越权工具")
        return filtered

# Backward-compatible alias, delegates to DI container
from app.core.container import LazyProxy

permission_manager = LazyProxy("permission_manager")
