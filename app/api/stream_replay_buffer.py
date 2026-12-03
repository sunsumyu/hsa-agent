"""
app/api/stream_replay_buffer.py
===============================
Detached SSE stream buffer supporting W3C `Last-Event-ID` breakpoint resume,
ring-buffer bounding, TTL cleanup, and tenant+user ownership enforcement.
"""

from __future__ import annotations

import asyncio
import json
import time
import uuid
from collections import deque
from dataclasses import dataclass, field
from typing import AsyncGenerator, Deque, Dict, List, Optional, Tuple

from loguru import logger

from app.core.context import tenant_context, user_context


def resolve_stream_actor(
    tenant_id: Optional[str] = None,
    user_id: Optional[str] = None,
) -> Tuple[str, str]:
    """Resolve effective (tenant_id, user_id) falling back to contextvars and 'default'."""
    eff_tenant = (tenant_id or "").strip() or tenant_context.get() or "default"
    eff_user = (user_id or "").strip() or user_context.get() or "default"
    return eff_tenant, eff_user


def stamp_sse_event_id(chunk: str, seq: int) -> str:
    """Ensure SSE frame carries an `id: <seq>` line before existing event/data fields."""
    normalized = chunk.rstrip("\r\n")
    lines = normalized.splitlines()
    if any(line.startswith("id:") for line in lines):
        return f"{normalized}\n\n"
    return f"id: {seq}\n{normalized}\n\n"


@dataclass
class BufferedSSEFrame:
    """Single numbered SSE frame stored inside StreamSessionHandle."""

    seq: int
    frame: str


@dataclass
class StreamSessionHandle:
    """Detached stream execution state shared between producer task and subscribers."""

    stream_id: str
    session_id: str
    tenant_id: str
    user_id: str
    domain: str
    created_at: float
    updated_at: float
    done: bool = False
    error: Optional[str] = None
    frames: Deque[BufferedSSEFrame] = field(default_factory=deque)
    next_seq: int = 1
    first_seq: int = 1
    condition: asyncio.Condition = field(default_factory=asyncio.Condition)
    task: Optional[asyncio.Task] = None


class StreamReplayBuffer:
    """In-memory bounded SSE replay buffer keyed by stream_id with ownership checks."""

    def __init__(
        self,
        *,
        max_frames_per_stream: int = 2000,
        ttl_seconds: float = 600.0,
        max_active_per_user: int = 10,
    ):
        self._max_frames = max(1, int(max_frames_per_stream))
        self._ttl_seconds = max(1.0, float(ttl_seconds))
        self._max_active_per_user = max(1, int(max_active_per_user))
        self._handles: Dict[str, StreamSessionHandle] = {}

    def prune_expired(self) -> int:
        """Remove completed stream handles whose TTL since last update has expired."""
        now = time.monotonic()
        expired_ids = [
            sid
            for sid, handle in self._handles.items()
            if handle.done and (now - handle.updated_at) > self._ttl_seconds
        ]
        for sid in expired_ids:
            self._handles.pop(sid, None)
        return len(expired_ids)

    def _active_count_for_actor(self, tenant_id: str, user_id: str) -> int:
        return sum(
            1
            for handle in self._handles.values()
            if not handle.done and handle.tenant_id == tenant_id and handle.user_id == user_id
        )

    def start_stream(
        self,
        source: AsyncGenerator[str, None],
        *,
        session_id: str,
        tenant_id: Optional[str] = None,
        user_id: Optional[str] = None,
        domain: str = "audit",
        stream_id: Optional[str] = None,
    ) -> StreamSessionHandle:
        """Detach source generator into a background task backed by a bounded ring buffer."""
        self.prune_expired()
        eff_tenant, eff_user = resolve_stream_actor(tenant_id, user_id)
        if self._active_count_for_actor(eff_tenant, eff_user) >= self._max_active_per_user:
            raise RuntimeError(f"活跃流式会话数已达上限 ({self._max_active_per_user})")

        sid = (stream_id or "").strip() or uuid.uuid4().hex
        now = time.monotonic()
        handle = StreamSessionHandle(
            stream_id=sid,
            session_id=session_id,
            tenant_id=eff_tenant,
            user_id=eff_user,
            domain=domain,
            created_at=now,
            updated_at=now,
            frames=deque(maxlen=self._max_frames),
        )
        self._handles[sid] = handle
        handle.task = asyncio.create_task(self._pump_source(handle, source))
        return handle

    async def _append_frame(self, handle: StreamSessionHandle, raw_chunk: str) -> None:
        async with handle.condition:
            seq = handle.next_seq
            handle.next_seq += 1
            stamped = stamp_sse_event_id(raw_chunk, seq)
            handle.frames.append(BufferedSSEFrame(seq=seq, frame=stamped))
            handle.first_seq = handle.frames[0].seq
            handle.updated_at = time.monotonic()
            handle.condition.notify_all()

    async def _pump_source(
        self,
        handle: StreamSessionHandle,
        source: AsyncGenerator[str, None],
    ) -> None:
        try:
            async for chunk in source:
                text = str(chunk or "")
                if not text.strip():
                    continue
                await self._append_frame(handle, text)
        except Exception as exc:
            logger.warning(f"[StreamReplayBuffer] producer failed stream={handle.stream_id}: {exc}")
            handle.error = str(exc)
            err_payload = json.dumps(
                {"stream_id": handle.stream_id, "error": str(exc)},
                ensure_ascii=False,
            )
            await self._append_frame(handle, f"event: error\ndata: {err_payload}\n\n")
        finally:
            if hasattr(source, "aclose"):
                try:
                    await source.aclose()
                except Exception as close_exc:
                    logger.debug(f"[StreamReplayBuffer] source aclose skipped: {close_exc}")
            async with handle.condition:
                handle.done = True
                handle.updated_at = time.monotonic()
                handle.condition.notify_all()

    def get_handle(
        self,
        stream_id: str,
        *,
        tenant_id: Optional[str] = None,
        user_id: Optional[str] = None,
    ) -> Optional[StreamSessionHandle]:
        """Look up stream handle after TTL pruning and verify (tenant_id, user_id) ownership."""
        self.prune_expired()
        handle = self._handles.get(stream_id)
        if handle is None:
            return None
        eff_tenant, eff_user = resolve_stream_actor(tenant_id, user_id)
        if (handle.tenant_id, handle.user_id) != (eff_tenant, eff_user):
            raise PermissionError("无权访问其他用户的流式任务")
        return handle

    async def subscribe(
        self,
        stream_id: str,
        *,
        last_event_id: int = 0,
        tenant_id: Optional[str] = None,
        user_id: Optional[str] = None,
    ) -> AsyncGenerator[str, None]:
        """Replay missed frames after last_event_id and live-tail until stream completes."""
        handle = self.get_handle(stream_id, tenant_id=tenant_id, user_id=user_id)
        if handle is None:
            expired_payload = json.dumps(
                {"stream_id": stream_id, "reason": "expired_or_not_found"},
                ensure_ascii=False,
            )
            yield f"event: stream_expired\ndata: {expired_payload}\n\n"
            return

        cursor = max(0, int(last_event_id or 0))
        sent_truncated = False
        while True:
            batch: List[str] = []
            async with handle.condition:
                if not sent_truncated and cursor > 0 and handle.first_seq > cursor + 1:
                    sent_truncated = True
                    trunc_payload = json.dumps(
                        {
                            "stream_id": stream_id,
                            "first_available_seq": handle.first_seq,
                            "requested_after": cursor,
                            "session_id": handle.session_id,
                        },
                        ensure_ascii=False,
                    )
                    batch.append(f"event: stream_truncated\ndata: {trunc_payload}\n\n")
                for item in handle.frames:
                    if item.seq > cursor:
                        batch.append(item.frame)
                        cursor = item.seq
                is_done = handle.done
                if not batch and not is_done:
                    await handle.condition.wait()
                    continue
            for out_frame in batch:
                yield out_frame
            if is_done:
                async with handle.condition:
                    tail = [item.frame for item in handle.frames if item.seq > cursor]
                    for item in handle.frames:
                        if item.seq > cursor:
                            cursor = item.seq
                for out_frame in tail:
                    yield out_frame
                break


stream_replay_buffer = StreamReplayBuffer()
