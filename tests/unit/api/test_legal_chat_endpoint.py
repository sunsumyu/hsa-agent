import json

from fastapi import FastAPI
from starlette.testclient import TestClient

from domains.legal.api.routes import legal_chat as legal_chat_module
from domains.legal.security.case_isolation import LegalEthicalWallError


def _make_legal_app() -> FastAPI:
    app = FastAPI()
    app.include_router(legal_chat_module.router)
    return app


def test_legal_chat_stream_endpoint(monkeypatch):
    """离线验证 /legal/chat SSE 响应契约、stream_replay_buffer 订阅与节点事件透传。"""
    seen = {}

    async def _fake_stream(req, **kwargs):
        seen["thread_id"] = req.thread_id
        seen["tenant_id"] = kwargs.get("tenant_id")
        seen["user_id"] = kwargs.get("user_id")
        for node in ("ALIGNER", "PLANNER", "GATE", "REPORTER"):
            yield f"data: {json.dumps({'node': node, 'status': 'ok'}, ensure_ascii=False)}\n\n"
        yield "data: [DONE]\n\n"

    monkeypatch.setattr(legal_chat_module, "verify_case_access", lambda *a, **kw: None)
    monkeypatch.setattr(legal_chat_module, "legal_stream_generator", _fake_stream)

    with TestClient(_make_legal_app()) as client:
        req_body = {
            "thread_id": "test-session-api-unit",
            "message": "张三持借条向法院起诉李四要求归还借款20万元，有银行转账记录流水。",
            "cause_of_action": "民间借贷纠纷",
        }
        response = client.post(
            "/legal/chat",
            json=req_body,
            headers={"X-Tenant-Id": "t1", "X-User-Id": "u1"},
        )
        assert response.status_code == 200
        assert "text/event-stream" in response.headers["content-type"]
        assert response.headers.get("x-stream-id")

        content = response.text
        assert "data:" in content
        assert "ALIGNER" in content
        assert "PLANNER" in content
        assert "GATE" in content
        assert "REPORTER" in content
        assert "[DONE]" in content
        assert seen == {
            "thread_id": "test-session-api-unit",
            "tenant_id": "t1",
            "user_id": "u1",
        }


def test_legal_chat_stream_endpoint_blocks_ethical_wall(monkeypatch):
    """伦理墙拒绝访问时，/legal/chat 必须返回 403，且不启动流式生成。"""
    called = False

    def _deny(*args, **kwargs):
        raise LegalEthicalWallError("伦理墙访问拦截：跨租户隔离限制")

    async def _should_not_run(*args, **kwargs):
        nonlocal called
        called = True
        yield "data: [DONE]\n\n"

    monkeypatch.setattr(legal_chat_module, "verify_case_access", _deny)
    monkeypatch.setattr(legal_chat_module, "legal_stream_generator", _should_not_run)

    with TestClient(_make_legal_app()) as client:
        response = client.post(
            "/legal/chat",
            json={"thread_id": "test-session-api", "message": "测试"},
        )
        assert response.status_code == 403
        assert called is False
