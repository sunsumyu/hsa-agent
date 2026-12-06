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

from app.api.egress.audience import resolve_audience
from app.api.egress.contracts import Audience
from app.api.egress.policy import OPS_PLANE, classify_request

_FORBIDDEN_BODY = {"ok": False, "error": "无权访问该资源"}


def register_plane_guard(app: FastAPI) -> None:
    """注册分面守卫中间件（须先于 CORS 注册，使 403 响应同样携带跨域头）。"""

    @app.middleware("http")
    async def plane_guard(request: Request, call_next: Callable[[Request], Awaitable[Response]]) -> Response:
        path = request.scope.get("path", "")
        if classify_request(request.method, path) == OPS_PLANE:
            if resolve_audience(request) is not Audience.ADMIN:
                logger.warning(f"🔒 [Egress] 运维面访问被拒绝: {request.method} {path}")
                return JSONResponse(status_code=403, content=_FORBIDDEN_BODY)
        return await call_next(request)
