"""
app/api/egress/frames.py
=========================
[出口门禁] 传输层协议帧：重放缓冲等传输组件构造协议帧的唯一入口

传输组件不得自行拼装协议帧文本。源流异常时的错误帧只携带用户安全提示：
原始异常只进日志与句柄的 error 字段（服务端可读），绝不下发。
"""

from __future__ import annotations

import json
from typing import Any, Dict

from app.api.events.sse_contract import SSEEvent, SSEEventType

STREAM_FAILURE_NOTICE = "流式处理中断，请稍后重试；如持续异常，请联系系统管理员。"


def stream_failure_frame(stream_id: str) -> str:
    """源流异常中断的错误帧（载荷为用户安全提示，不含异常原文）。"""
    return SSEEvent(
        event=SSEEventType.ERROR,
        data={"stream_id": stream_id, "error": STREAM_FAILURE_NOTICE},
    ).to_sse_packet()


def transport_frame(event: str, data: Dict[str, Any]) -> str:
    """传输层控制帧（stream_expired / stream_truncated）：载荷只应含流标识与序号。"""
    payload = json.dumps(data, ensure_ascii=False)
    lines = [f"event: {event}"] + [f"data: {line}" for line in payload.splitlines()]
    return "\n".join(lines) + "\n\n"
