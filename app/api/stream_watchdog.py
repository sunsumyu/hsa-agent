"""
app/api/stream_watchdog.py
==========================
流式推演空闲看门狗与心跳保活工具。

通过 `asyncio.wait` 监控上游异步事件流（不取消未完成的 `__anext__` 协程）：
1. 超过 `heartbeat_interval_s` 无新事件时产出心跳信号 `(True, None)`，供协调器经 `EgressGate` 下发保活进度；
2. 连续 `idle_timeout_s` 无真实事件产出时主动取消上游任务并抛出 `StreamIdleTimeoutError`，防止会话活性死锁。
"""

from __future__ import annotations

import asyncio
from contextlib import suppress
from typing import AsyncIterator, Optional, Tuple, TypeVar

T = TypeVar("T")


class StreamIdleTimeoutError(TimeoutError):
    """上游流式推演长时间无事件产出的空闲熔断异常。"""


async def iter_events_with_watchdog(
    stream: AsyncIterator[T],
    *,
    idle_timeout_s: float = 90.0,
    heartbeat_interval_s: float = 15.0,
) -> AsyncIterator[Tuple[bool, Optional[T]]]:
    """包装异步事件流，产出 `(is_heartbeat, event)`。"""
    loop = asyncio.get_running_loop()
    iterator = stream.__aiter__()
    last_event_at = loop.time()
    pending: Optional[asyncio.Task[T]] = None

    try:
        while True:
            if pending is None:
                pending = asyncio.create_task(iterator.__anext__())

            elapsed = loop.time() - last_event_at
            remaining_idle = idle_timeout_s - elapsed if idle_timeout_s > 0 else float("inf")
            if remaining_idle <= 0:
                raise StreamIdleTimeoutError(f"流式推演连续 {idle_timeout_s:.0f}s 无响应，已触发活性熔断")

            wait_timeout = (
                min(heartbeat_interval_s, remaining_idle)
                if heartbeat_interval_s > 0
                else (remaining_idle if remaining_idle != float("inf") else None)
            )
            done, _ = await asyncio.wait({pending}, timeout=wait_timeout)

            if pending not in done:
                if idle_timeout_s > 0 and (loop.time() - last_event_at) >= idle_timeout_s:
                    raise StreamIdleTimeoutError(f"流式推演连续 {idle_timeout_s:.0f}s 无响应，已触发活性熔断")
                yield True, None
                continue

            completed = pending
            pending = None
            try:
                event = completed.result()
            except StopAsyncIteration:
                break
            last_event_at = loop.time()
            yield False, event
    finally:
        if pending is not None and not pending.done():
            pending.cancel()
            with suppress(asyncio.CancelledError, StopAsyncIteration, Exception):
                await pending
        aclose = getattr(iterator, "aclose", None)
        if callable(aclose):
            with suppress(Exception):
                await aclose()
