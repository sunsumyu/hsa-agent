"""
domains/legal/security/case_isolation.py
========================================
法律智能体接口鉴权与案件级伦理墙 (Chinese Wall) 访问控制：
1. 若配置了 LEGAL_API_AUTH_TOKEN，则强制校验 Bearer / X-Legal-Api-Key 令牌；
2. 校验会话 thread_id 的租户/律师归属权，防止跨客户或跨经办人串访案件材料；
3. 生成租户/用户隔离的持久化 LangGraph thread_id 命名空间。
"""

from __future__ import annotations

import hmac
import os
from typing import Any, Mapping, Optional


class LegalAuthError(PermissionError):
    """API 鉴权失败（对应 HTTP 401）。"""


class LegalEthicalWallError(PermissionError):
    """跨租户/跨案件越权访问拦截（对应 HTTP 403）。"""


def _get_header_ci(headers: Optional[Mapping[str, str]], key: str) -> str:
    if not headers:
        return ""
    target = key.lower()
    for k, v in headers.items():
        if str(k).lower() == target and v is not None:
            return str(v).strip()
    return ""


def verify_legal_api_auth(headers: Optional[Mapping[str, str]]) -> None:
    """若环境变量 LEGAL_API_AUTH_TOKEN 非空，严格比对请求头中的访问令牌。"""
    expected = (os.getenv("LEGAL_API_AUTH_TOKEN") or "").strip()
    if not expected:
        return

    auth_hdr = _get_header_ci(headers, "authorization")
    bearer_token = auth_hdr[7:].strip() if auth_hdr.lower().startswith("bearer ") else ""
    api_key = _get_header_ci(headers, "x-legal-api-key")
    provided = bearer_token or api_key

    if not provided or not hmac.compare_digest(provided, expected):
        raise LegalAuthError("法律服务接口未授权或访问令牌无效")


def verify_case_access(
    session_id: str,
    *,
    tenant_id: Optional[str] = None,
    user_id: Optional[str] = None,
    store: Optional[Any] = None,
) -> None:
    """校验当前请求主体是否有权访问目标案件会话，阻断跨客户/跨经办人串扰。"""
    cleaned_sid = (session_id or "").strip()
    if not cleaned_sid:
        return

    if tenant_id is None or user_id is None:
        from app.core.context.context import principal_context

        principal = principal_context.get()
        if principal is not None:
            if tenant_id is None:
                tenant_id = getattr(principal, "tenant_id", None)
            if user_id is None:
                user_id = getattr(principal, "user_id", None)

    active_store = store
    if active_store is None:
        from app.core.memory.session_store import session_store

        active_store = session_store

    if not active_store.has_session(cleaned_sid):
        return

    owned = active_store.get_session(cleaned_sid, tenant_id=tenant_id, user_id=user_id)
    if owned is None:
        raise LegalEthicalWallError(
            f"伦理墙访问拦截：当前身份无权访问案件会话 '{cleaned_sid}'，存在利益冲突或跨租户隔离限制。"
        )


def build_scoped_thread_id(
    session_id: str,
    tenant_id: Optional[str] = None,
    user_id: Optional[str] = None,
) -> str:
    """构建带租户与用户边界的 LangGraph 检查点 thread_id。"""
    cleaned_sid = (session_id or "").strip()
    eff_tenant = (tenant_id or "").strip() or "default"
    eff_user = (user_id or "").strip() or "default"
    if eff_tenant == "default" and eff_user == "default":
        return cleaned_sid
    return f"{eff_tenant}:{eff_user}:{cleaned_sid}"
