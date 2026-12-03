"""
app/api/routes/streams.py
=========================
Thin controller exposing W3C `Last-Event-ID` SSE resume endpoint.
"""

from __future__ import annotations

from typing import Optional

from fastapi import APIRouter, Query, Request
from fastapi.responses import StreamingResponse

from app.api.stream_replay_buffer import stream_replay_buffer

router = APIRouter()


def _parse_last_event_id(request: Request, query_last_id: int) -> int:
    hdr_val = request.headers.get("Last-Event-ID")
    if hdr_val is not None and str(hdr_val).strip():
        try:
            return max(0, int(str(hdr_val).strip()))
        except ValueError:
            return max(0, query_last_id)
    return max(0, query_last_id)


@router.get("/api/v1/streams/{stream_id}/resume")
async def resume_sse_stream(
    stream_id: str,
    request: Request,
    last_event_id: int = Query(default=0, ge=0),
    user_id: Optional[str] = Query(default=None),
):
    """Resume a detached SSE stream from Last-Event-ID with ownership verification."""
    eff_last_id = _parse_last_event_id(request, last_event_id)
    eff_user = request.headers.get("X-User-Id") or user_id
    eff_tenant = request.headers.get("X-Tenant-Id")

    stream_replay_buffer.get_handle(
        stream_id,
        tenant_id=eff_tenant,
        user_id=eff_user,
    )

    return StreamingResponse(
        stream_replay_buffer.subscribe(
            stream_id,
            last_event_id=eff_last_id,
            tenant_id=eff_tenant,
            user_id=eff_user,
        ),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache, no-store, must-revalidate",
            "Connection": "keep-alive",
            "Content-Type": "text/event-stream; charset=utf-8",
            "X-Stream-Id": stream_id,
        },
    )
