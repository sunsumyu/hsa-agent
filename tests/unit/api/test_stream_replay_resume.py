"""
tests/unit/api/test_stream_replay_resume.py
===========================================
Offline tests for StreamReplayBuffer, W3C Last-Event-ID resume endpoint,
cross-user 403 ownership isolation, ring-buffer truncation, and chat/legal SSE wrapping.
"""

from __future__ import annotations

import asyncio
import json
from unittest.mock import patch

import pytest
from fastapi import FastAPI
from starlette.testclient import TestClient

from app.api.envelope import register_api_exception_handlers
from app.api.routes.chat import router as chat_router
from domains.legal.api.routes.legal_chat import router as legal_router
from app.api.routes.streams import router as streams_router
from app.api.stream_replay_buffer import StreamReplayBuffer, stream_replay_buffer


@pytest.mark.asyncio
async def test_detached_producer_and_last_event_id_resume():
    buf = StreamReplayBuffer(max_frames_per_stream=100, ttl_seconds=60.0)
    gate = asyncio.Event()
    finished = False

    async def slow_producer():
        nonlocal finished
        yield "event: status\ndata: step-1\n\n"
        yield "event: message\ndata: part-1\n\n"
        await gate.wait()
        yield "event: message\ndata: part-2\n\n"
        yield "event: done\ndata: [DONE]\n\n"
        finished = True

    handle = buf.start_stream(slow_producer(), session_id="s-1", tenant_id="t1", user_id="u1")

    sub1 = buf.subscribe(handle.stream_id, tenant_id="t1", user_id="u1")
    first = await anext(sub1)
    assert first.startswith("id: 1\nevent: status\ndata: step-1")
    await sub1.aclose()

    gate.set()
    await asyncio.sleep(0.05)
    assert finished is True
    assert handle.done is True

    replayed = [
        pkt
        async for pkt in buf.subscribe(handle.stream_id, last_event_id=1, tenant_id="t1", user_id="u1")
    ]
    assert len(replayed) == 3
    assert replayed[0].startswith("id: 2\nevent: message\ndata: part-1")
    assert replayed[1].startswith("id: 3\nevent: message\ndata: part-2")
    assert replayed[2].startswith("id: 4\nevent: done\ndata: [DONE]")


@pytest.mark.asyncio
async def test_stream_truncation_and_expiration_events():
    buf = StreamReplayBuffer(max_frames_per_stream=2, ttl_seconds=60.0)

    async def burst():
        for idx in range(1, 5):
            yield f"event: message\ndata: chunk-{idx}\n\n"

    handle = buf.start_stream(burst(), session_id="s-trunc", tenant_id="t1", user_id="u1")
    assert handle.task is not None
    await handle.task

    frames = [
        pkt
        async for pkt in buf.subscribe(handle.stream_id, last_event_id=1, tenant_id="t1", user_id="u1")
    ]
    assert frames[0].startswith("event: stream_truncated\n")
    assert '"first_available_seq": 3' in frames[0]
    assert frames[1].startswith("id: 3\n")
    assert frames[2].startswith("id: 4\n")

    expired = [
        pkt
        async for pkt in buf.subscribe("missing-stream-id", last_event_id=0, tenant_id="t1", user_id="u1")
    ]
    assert len(expired) == 1
    assert expired[0].startswith("event: stream_expired\n")


def _build_test_app() -> FastAPI:
    app = FastAPI()
    register_api_exception_handlers(app)
    app.include_router(chat_router)
    app.include_router(legal_router)
    app.include_router(streams_router)
    return app


def test_http_resume_enforces_user_isolation_and_replays_chat_and_legal():
    app = _build_test_app()
    client = TestClient(app, raise_server_exceptions=False)

    async def fake_audit_stream(**kwargs):
        is_sse = kwargs.get("stream_format") == "sse"
        if not is_sse:
            yield "[[[ENGINE:qwen]]]"
            yield "传统文本模式正文"
            return
        yield "event: engine\ndata: qwen\n\n"
        yield "event: message\ndata: 第一段结论\n\n"
        yield "event: message\ndata: 第二段结论\n\n"
        yield "event: done\ndata: [DONE]\n\n"

    with patch("app.api.routes.chat.chat_stream_coordinator.coordinate_stream", side_effect=fake_audit_stream):
        sse_resp = client.post(
            "/agent/chat?format=sse",
            json={"message": "排查异常明细", "session_id": "s-http"},
            headers={"Accept": "text/event-stream", "X-User-Id": "alice"},
        )
        assert sse_resp.status_code == 200
        stream_id = sse_resp.headers.get("x-stream-id")
        assert stream_id
        assert "id: 1\nevent: engine\ndata: qwen" in sse_resp.text

        forbidden = client.get(
            f"/api/v1/streams/{stream_id}/resume",
            headers={"Last-Event-ID": "1", "X-User-Id": "bob"},
        )
        assert forbidden.status_code == 403
        err_body = json.loads(forbidden.text)
        assert err_body["ok"] is False
        assert "无权访问" in err_body["error"]

        resumed = client.get(
            f"/api/v1/streams/{stream_id}/resume",
            headers={"Last-Event-ID": "2", "X-User-Id": "alice"},
        )
        assert resumed.status_code == 200
        assert "第一段结论" not in resumed.text
        assert "id: 3\nevent: message\ndata: 第二段结论" in resumed.text
        assert "id: 4\nevent: done\ndata: [DONE]" in resumed.text

        legacy_resp = client.post(
            "/agent/chat",
            json={"message": "排查异常明细", "session_id": "s-legacy"},
            headers={"X-User-Id": "alice"},
        )
        assert legacy_resp.status_code == 200
        assert "x-stream-id" not in legacy_resp.headers
        assert legacy_resp.text == "[[[ENGINE:qwen]]]传统文本模式正文"

    async def fake_legal_gen(*args, **kwargs):
        yield "data: {\"node\": \"ALIGNER\"}\n\n"
        yield "data: [DONE]\n\n"

    with patch("domains.legal.api.routes.legal_chat.legal_stream_generator", side_effect=fake_legal_gen):
        legal_resp = client.post(
            "/legal/chat",
            json={"thread_id": "leg-1", "message": "借款合同核查"},
            headers={"X-User-Id": "alice"},
        )
        assert legal_resp.status_code == 200
        assert legal_resp.headers.get("x-stream-id")
        assert 'id: 1\ndata: {"node": "ALIGNER"}' in legal_resp.text

    stream_replay_buffer._handles.clear()
