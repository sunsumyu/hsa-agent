"""
app/api/egress/errors.py
========================
[出口门禁] 错误出口：原始异常不得直达客户端

管理员回原文便于排查；普通用户只回经标识符过滤的文案，
未归类的内部异常只回通用提示并附追踪编号（完整信息只进日志）。
"""

from __future__ import annotations

import uuid
from typing import Any, Dict, Optional

from loguru import logger

from app.api.egress.audience import resolve_audience
from app.api.egress.contracts import Audience
from app.skills.security.protocol_filter import sanitize_answer_text

_INTERNAL_ERROR_USER = "内部服务器错误，请稍后重试；如持续异常，请联系系统管理员"
_GENERIC_FAILURE = "操作执行失败，请稍后重试"
# 校验类文案保留自然语言，仅掩码物理表名与下划线标识符
_ERROR_MASK = dict(leak_patterns=False, mask_identifiers=True, mask_sql_keywords=False)


def user_facing_error(request: Any, exc: BaseException, *, default: str) -> str:
    """校验类异常文案：管理员原文，普通用户经标识符过滤。"""
    detail = str(exc).strip()
    if resolve_audience(request) is Audience.ADMIN:
        return detail or default
    return sanitize_answer_text(detail, **_ERROR_MASK) or default


def internal_error_text(request: Any, exc: BaseException) -> str:
    """未归类异常：普通用户只拿通用提示与追踪编号。"""
    if resolve_audience(request) is Audience.ADMIN:
        return f"内部服务器错误: {exc}"
    trace = error_trace_suffix()
    logger.error(f"❌ [APIExceptionHandler] 内部异常追踪编号 {trace}: {exc}")
    return f"{_INTERNAL_ERROR_USER}（追踪编号：`{trace}`）。"


def error_trace_suffix() -> str:
    return uuid.uuid4().hex[:8]


def user_safe_result(request: Any, result: Optional[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
    """业务层字典结果里的错误消息：管理员原文；普通用户按下述规则渲染。

    业务层以宽泛 except 捕获的异常结果带 internal 标记，与面向用户的校验失败（如「会话不存在」）
    区分：内部异常回通用失败提示，校验失败保留文案并掩码物理标识符。不以内容猜测。
    """
    if not isinstance(result, dict) or resolve_audience(request) is Audience.ADMIN:
        return result
    if result.get("status") != "error" and result.get("ok") is not False:
        return result
    safe = dict(result)
    is_internal = bool(safe.pop("internal", None))
    for key in ("error", "message"):
        if isinstance(safe.get(key), str):
            if is_internal:
                safe[key] = _GENERIC_FAILURE
            else:
                safe[key] = sanitize_answer_text(safe[key], **_ERROR_MASK) or _GENERIC_FAILURE
    return safe
