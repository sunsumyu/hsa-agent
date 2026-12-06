"""
app/api/egress/audience.py
==========================
[出口门禁] 受众确认：特权的唯一依据

管理员身份只来自服务端可验证的事实，绝不来自客户端自报的请求头：
1. 配置了 ARGUS_ADMIN_TOKEN 时，请求必须携带匹配的令牌（Bearer 或 X-Argus-Admin-Token）；
2. 未配置令牌时，仅「本机直连」视为管理员（开发模式），启动时打印告警；
3. 其余一律按普通用户处理（fail-closed）。
"""

from __future__ import annotations

import hmac
import ipaddress
import os
from typing import Any

from loguru import logger

from app.api.egress.contracts import Audience

ADMIN_TOKEN_ENV = "ARGUS_ADMIN_TOKEN"
_ADMIN_TOKEN_HEADER = "x-argus-admin-token"
_PROXY_FORWARDING_HEADERS = ("x-forwarded-for", "x-forwarded-host", "x-real-ip", "x-forwarded-proto")


def _header(headers: Any, name: str) -> str:
    """大小写不敏感地读取请求头（兼容普通 dict 形态）；非字符串值一律视为缺失。"""
    if headers is None:
        return ""
    raw = None
    try:
        raw = headers.get(name)
    except Exception:
        raw = None
    if isinstance(raw, str) and raw.strip():
        return raw.strip()
    try:
        for key, value in headers.items():
            if str(key).lower() == name and isinstance(value, str) and value.strip():
                return value.strip()
    except Exception as exc:
        # 请求头不可枚举（非标准请求对象）：按缺失处理，读不到凭据就不得放行
        logger.debug(f"[Egress] 请求头不可枚举，按缺失处理: {exc!r}")
    return ""


def _provided_credential(headers: Any) -> str:
    auth = _header(headers, "authorization")
    if auth.lower().startswith("bearer "):
        return auth[7:].strip()
    return _header(headers, _ADMIN_TOKEN_HEADER)


def _is_loopback_host(host: str) -> bool:
    if host == "localhost":
        return True
    try:
        return ipaddress.ip_address(host.strip("[]")).is_loopback
    except ValueError:
        return False


def is_direct_loopback(request: Any) -> bool:
    """本机直连：客户端地址为回环地址，且没有经代理转发的迹象。"""
    client = getattr(request, "client", None)
    host = getattr(client, "host", None)
    if not isinstance(host, str) or not _is_loopback_host(host):
        return False
    headers = getattr(request, "headers", None)
    return not any(_header(headers, name) for name in _PROXY_FORWARDING_HEADERS)


def admin_token_configured() -> bool:
    return bool((os.getenv(ADMIN_TOKEN_ENV) or "").strip())


def log_admin_trust_mode() -> None:
    """启动时提示管理员信任模式（main.py lifespan 调用）。"""
    if admin_token_configured():
        logger.info(f"🔒 [Egress] 管理员视图由 {ADMIN_TOKEN_ENV} 令牌确认。")
    else:
        logger.warning(
            f"⚠️ [SECURITY] 未配置 {ADMIN_TOKEN_ENV}：管理员视图仅对本机直连开放，"
            "生产环境必须配置，否则远程管理员将无法使用运维面。"
        )


def resolve_audience(request: Any) -> Audience:
    """解析请求的受众。任何无法确认的情况都归普通用户。"""
    headers = getattr(request, "headers", None)
    expected = (os.getenv(ADMIN_TOKEN_ENV) or "").strip()
    if expected:
        provided = _provided_credential(headers)
        if provided and hmac.compare_digest(provided.encode("utf-8"), expected.encode("utf-8")):
            return Audience.ADMIN
        return Audience.END_USER
    return Audience.ADMIN if is_direct_loopback(request) else Audience.END_USER
