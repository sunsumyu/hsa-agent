"""
app/api/egress/route_guard.py
=============================
[出口门禁] 路由分面守卫：用户面 / 运维面的唯一执行点

所有 API 请求先经此判定分面（策略见 policy.ROUTE_PLANE）：运维面仅管理员可达，
未登记的 API 路由默认按运维面处理。静态资源与单页应用路由不归此守卫管辖。
"""

from __future__ import annotations

from typing import Awaitable, Callable

from fastapi import FastAPI, Request, Response
from fastapi.responses import JSONResponse
from loguru import logger

from app.api.egress.audience import resolve_principal
from app.api.egress.contracts import Audience
from app.api.egress.policy import OPS_PLANE, USER_PLANE, classify_request
from app.core.context.context import principal_context, tenant_context, user_context
from app.core.governance.policy_engine import get_governance_policy

_FORBIDDEN_BODY = {"ok": False, "error": "无权访问该资源"}
_UNAUTHORIZED_BODY = {"ok": False, "error": "需要有效的身份认证"}


def _safe_record_auth_deny(
    *,
    request: Request,
    path: str,
    plane: str,
    principal: object,
    status_code: int,
    summary: str,
) -> None:
    """Safely record an auth_deny event without ever breaking request handling."""
    try:
        if not get_governance_policy().audit.enabled:
            return
        from app.core.governance.audit_trail import get_audit_trail

        session_id = request.headers.get("X-Session-Id") or request.query_params.get("session_id")
        get_audit_trail().record(
            event_type="auth_deny",
            session_id=session_id,
            principal_id=getattr(principal, "user_id", "anonymous"),
            role=getattr(principal, "role", "junior"),
            tenant_id=getattr(principal, "tenant_id", None),
            action=f"{request.method} {path}",
            outcome=f"denied_{status_code}",
            input_summary=summary,
            params_sanitized={
                "method": request.method,
                "path": path,
                "plane": plane,
                "status_code": status_code,
                "auth_source": getattr(principal, "auth_source", "anonymous"),
            },
            result_pointer={"status_code": status_code, "plane": plane},
        )
    except Exception as exc:
        logger.warning("[Egress] Failed to record auth_deny audit event: {}", exc)


def register_plane_guard(app: FastAPI) -> None:
    """注册分面守卫中间件（须先于 CORS 注册，使 403 响应同样携带跨域头）。"""

    @app.middleware("http")
    async def plane_guard(request: Request, call_next: Callable[[Request], Awaitable[Response]]) -> Response:
        path = request.scope.get("path", "")
        plane = classify_request(request.method, path)
        principal = resolve_principal(request)
        if plane == OPS_PLANE and principal.audience is not Audience.ADMIN:
            logger.warning(f"🔒 [Egress] 运维面访问被拒绝: {request.method} {path}")
            _safe_record_auth_deny(
                request=request,
                path=path,
                plane=plane,
                principal=principal,
                status_code=403,
                summary=f"OPS_PLANE access denied: {request.method} {path}",
            )
            return JSONResponse(status_code=403, content=_FORBIDDEN_BODY)
        if (
            plane == USER_PLANE
            and get_governance_policy().auth.require_jwt
            and principal.auth_source == "anonymous"
        ):
            logger.warning(f"🔒 [Egress] 用户面未认证访问被拒绝: {request.method} {path}")
            _safe_record_auth_deny(
                request=request,
                path=path,
                plane=plane,
                principal=principal,
                status_code=401,
                summary=f"USER_PLANE unauthenticated access denied: {request.method} {path}",
            )
            return JSONResponse(status_code=401, content=_UNAUTHORIZED_BODY)

        p_tok = principal_context.set(principal)
        u_tok = user_context.set(principal.user_id)
        t_tok = tenant_context.set(principal.tenant_id)
        try:
            return await call_next(request)
        finally:
            tenant_context.reset(t_tok)
            user_context.reset(u_tok)
            principal_context.reset(p_tok)
