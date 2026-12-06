import pytest
from unittest.mock import AsyncMock, MagicMock, patch
from fastapi import FastAPI, BackgroundTasks, Request
from starlette.testclient import TestClient
from app.api.chat_stream_coordinator import ChatStreamCoordinator, chat_stream_coordinator
from app.api.routes.chat import router as chat_router


@pytest.fixture
def mock_app_state():
    app = FastAPI()
    app.state.saver = None
    app.include_router(chat_router)
    return app


ADMIN_TOKEN = "unit-admin-token"


def _audience_request(monkeypatch, *, admin: bool, headers=None) -> MagicMock:
    """构造携带受众凭据的请求：管理员身份只来自服务端令牌，客户端自报角色一律无效。"""
    monkeypatch.delenv("ARGUS_ADMIN_TOKEN", raising=False)
    req = MagicMock(spec=Request)
    req.headers = dict(headers or {})
    req.query_params = {}
    if admin:
        monkeypatch.setenv("ARGUS_ADMIN_TOKEN", ADMIN_TOKEN)
        req.headers["Authorization"] = f"Bearer {ADMIN_TOKEN}"
    req.app.state.saver = None
    return req


def _assert_visibility(text: str, needle: str, visible: bool):
    assert (needle in text) is visible, f"{needle!r} 可见性应为 {visible}"


@pytest.mark.asyncio
@pytest.mark.parametrize("admin", [False, True], ids=["end-user", "admin"])
async def test_engine_headers_and_thought_tray_are_admin_only(admin, monkeypatch):
    """引擎型号与推演托盘仅管理员可见；普通用户（即使自报 X-User-Role）只收阶段状态与交付报告。"""
    coordinator = ChatStreamCoordinator()

    # 模拟图执行器
    mock_executor = MagicMock()
    mock_snapshot = MagicMock()
    mock_snapshot.next = []
    mock_snapshot.values = {}
    mock_executor.aget_state = AsyncMock(return_value=mock_snapshot)

    async def fake_stream_events(*args, **kwargs):
        yield {
            "event": "on_chat_model_stream",
            "name": "model_step",
            "metadata": {"langgraph_node": "PLANNER"},
            "data": {"chunk": MagicMock(content="分析报告规划中")},
        }
        yield {
            "event": "on_chain_start",
            "name": "REPORTER",
            "metadata": {"langgraph_node": "REPORTER"},
            "data": {},
        }
        yield {
            "event": "on_chat_model_stream",
            "name": "reporter_step",
            "metadata": {"langgraph_node": "REPORTER"},
            "data": {"chunk": MagicMock(content="最终核查交付报告")},
        }

    mock_executor.astream_events = fake_stream_events
    # 普通用户一侧携带伪造的角色头：旧实现据此提权，现在必须无效
    mock_request = _audience_request(
        monkeypatch, admin=admin, headers=None if admin else {"X-User-Role": "admin"}
    )
    mock_bg = MagicMock(spec=BackgroundTasks)

    with (
        patch("domains.hsa.api.hsa_stream_coordinator.get_graph_executor", return_value=(mock_executor, "deepseek-chat")),
        patch("app.core.memory.history.HistoryManager.get_history", return_value=[]),
        patch("app.core.memory.history.HistoryManager.save_turn") as mock_save,
        patch("app.core.memory.history.HistoryManager.dump_debug_history") as mock_dump,
    ):
        chunks = [
            chunk
            async for chunk in coordinator.coordinate_stream(
                request=mock_request,
                background_tasks=mock_bg,
                session_id=f"test_sess_01_{admin}",
                model_id="deepseek-chat",
                message="排查大额结算",
            )
        ]

    full_text = "".join(chunks)
    for admin_only in ("[[[ENGINE:deepseek-chat]]]", "[[[VERSION:deepseek-chat]]]", ":::thought", "分析报告规划中"):
        _assert_visibility(full_text, admin_only, admin)
    # 阶段状态与交付报告对所有受众可见
    assert "[[[STATUS:正在生成专项稽核报告...]]]" in full_text
    assert "最终核查交付报告" in full_text
    # 验证历史持久化被调用
    mock_save.assert_called_once()
    mock_dump.assert_called_once()


@pytest.mark.asyncio
async def test_chat_stream_coordinator_exception_handling():
    coordinator = ChatStreamCoordinator()

    mock_executor = MagicMock()
    mock_snapshot = MagicMock()
    mock_snapshot.next = []
    mock_executor.aget_state = AsyncMock(return_value=mock_snapshot)

    async def broken_stream_events(*args, **kwargs):
        raise RuntimeError("LLM Connection Refused 502")
        yield {}

    mock_executor.astream_events = broken_stream_events

    with patch("domains.hsa.api.hsa_stream_coordinator.get_graph_executor", return_value=(mock_executor, "qwen-max")):
        with patch("app.core.memory.history.HistoryManager.get_history", return_value=[]):
            with patch("app.core.memory.history.HistoryManager.save_turn") as mock_save:
                with patch("app.infra.usage_tracker.UsageTracker.record_failure") as mock_fail:
                    mock_request = MagicMock(spec=Request)
                    mock_request.app.state.saver = None
                    mock_bg = MagicMock(spec=BackgroundTasks)

                    chunks = []
                    async for chunk in coordinator.coordinate_stream(
                        request=mock_request,
                        background_tasks=mock_bg,
                        session_id="test_sess_err",
                        model_id="qwen-max",
                        message="查询",
                    ):
                        chunks.append(chunk)

                    full_text = "".join(chunks)
                    assert len(chunks) > 0
                    mock_fail.assert_called_once()
                    mock_save.assert_called_once()


def test_chat_route_endpoint(mock_app_state):
    client = TestClient(mock_app_state)

    async def dummy_gen(*args, **kwargs):
        yield "[[[ENGINE:mock-engine]]]"
        yield "Hello Stream"

    with patch.object(chat_stream_coordinator, "coordinate_stream", side_effect=dummy_gen):
        resp = client.post(
            "/agent/chat",
            json={"message": "你好", "session_id": "test_s1"},
        )
        assert resp.status_code == 200
        assert "Hello Stream" in resp.text
        assert resp.headers["cache-control"] == "no-cache, no-store, must-revalidate"


@pytest.mark.asyncio
@pytest.mark.parametrize("stream_format", ["legacy", "sse"])
async def test_reporter_raw_stream_is_buffered_and_final_guarded_report_is_delivered(stream_format):
    coordinator = ChatStreamCoordinator()
    raw_draft = (
        "初步核查认为本案违反《虚假医保特别法》第九十九条及医保发〔2023〕X号，需要退回全部违规资金并处五倍罚款。"
    )
    guarded_report = (
        "# 📋 医保专项稽核报告\n\n## 四、核查结论\n\n[已拦截未核验法规引用]\n\n"
        "## 六、证据链溯源明细\n| Citation ID | 来源类型 |"
    )

    mock_executor = MagicMock()
    mock_snapshot = MagicMock()
    mock_snapshot.next = []
    mock_snapshot.values = {}
    mock_executor.aget_state = AsyncMock(return_value=mock_snapshot)

    async def fake_stream_events(*args, **kwargs):
        yield {
            "event": "on_chain_start",
            "name": "REPORTER",
            "metadata": {"langgraph_node": "REPORTER"},
            "data": {},
        }
        yield {
            "event": "on_chat_model_stream",
            "name": "reporter_llm",
            "metadata": {"langgraph_node": "REPORTER"},
            "data": {"chunk": MagicMock(content=raw_draft)},
        }
        yield {
            "event": "on_chain_end",
            "name": "REPORTER",
            "metadata": {"langgraph_node": "REPORTER"},
            "data": {"output": {"messages": [MagicMock(content=guarded_report)]}},
        }

    mock_executor.astream_events = fake_stream_events
    mock_request = MagicMock(spec=Request)
    mock_request.app.state.saver = None
    mock_request.headers = {}
    mock_request.query_params = {}
    mock_bg = MagicMock(spec=BackgroundTasks)

    with (
        patch("domains.hsa.api.hsa_stream_coordinator.get_graph_executor", return_value=(mock_executor, "qwen-max")),
        patch("app.core.memory.history.HistoryManager.get_history", return_value=[]),
        patch("app.core.memory.history.HistoryManager.save_turn") as mock_save,
        patch("app.core.memory.history.HistoryManager.dump_debug_history"),
    ):
        chunks = [
            c
            async for c in coordinator.coordinate_stream(
                request=mock_request,
                background_tasks=mock_bg,
                session_id=f"sess_guard_{stream_format}",
                model_id="qwen-max",
                message="排查分解住院",
                stream_format=stream_format,
            )
        ]

    full_output = "".join(chunks)
    assert "虚假医保特别法" not in full_output
    assert "## 六、证据链溯源明细" in full_output
    assert "[已拦截未核验法规引用]" in full_output
    persisted = mock_save.call_args.args[2]
    assert "虚假医保特别法" not in persisted
    assert "## 六、证据链溯源明细" in persisted


@pytest.mark.asyncio
async def test_legacy_stream_omits_inline_meta_and_route_sets_session_header(mock_app_state):
    """legacy 纯文本流不应向前端气泡内联 :::meta 帧，且响应头透传 X-Session-Id"""
    coordinator = ChatStreamCoordinator()
    mock_executor = MagicMock()
    mock_snapshot = MagicMock()
    mock_snapshot.next = []
    mock_snapshot.values = {}
    mock_executor.aget_state = AsyncMock(return_value=mock_snapshot)

    async def fake_stream_events(*args, **kwargs):
        yield {
            "event": "on_chain_start",
            "name": "LangGraph",
            "run_id": "01a24167-644f-7b30-abb0-29fd864a7d2f",
            "metadata": {},
            "data": {},
        }
        yield {
            "event": "on_chat_model_stream",
            "name": "reporter_llm",
            "metadata": {"langgraph_node": "REPORTER"},
            "data": {"chunk": MagicMock(content="正式核查结论")},
        }

    mock_executor.astream_events = fake_stream_events
    mock_request = MagicMock(spec=Request)
    mock_request.app.state.saver = None
    mock_request.headers = {}
    mock_request.query_params = {}
    mock_bg = MagicMock(spec=BackgroundTasks)

    with (
        patch("domains.hsa.api.hsa_stream_coordinator.get_graph_executor", return_value=(mock_executor, "default")),
        patch("app.core.memory.history.HistoryManager.get_history", return_value=[]),
        patch("app.core.memory.history.HistoryManager.save_turn"),
        patch("app.core.memory.history.HistoryManager.dump_debug_history"),
    ):
        chunks = [
            c
            async for c in coordinator.coordinate_stream(
                request=mock_request,
                background_tasks=mock_bg,
                session_id="sess-no-meta",
                model_id="default",
                message="排查异常",
                stream_format="legacy",
            )
        ]

    full_text = "".join(chunks)
    assert ":::meta" not in full_text
    assert "正式核查结论" in full_text

    client = TestClient(mock_app_state)
    async def dummy_gen(*args, **kwargs):
        yield "ok"

    with patch.object(chat_stream_coordinator, "coordinate_stream", side_effect=dummy_gen):
        resp = client.post("/agent/chat", json={"message": "你好", "session_id": "sess-hdr-1"})
        assert resp.status_code == 200
        assert resp.headers.get("x-session-id") == "sess-hdr-1"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "admin,role_header,expect_trace",
    [
        (False, "", False),
        (False, "user", False),
        (False, "admin", False),  # 客户端自报 admin 不再是任何判据
        (True, "", True),
        (True, "user", True),     # 角色头不影响令牌确认的管理员身份
    ],
    ids=["anonymous", "role-user", "spoofed-role-admin", "token", "token-with-role-user"],
)
async def test_tool_trace_only_emitted_for_server_verified_admin(admin, role_header, expect_trace, monkeypatch):
    """普通用户流严禁下发 :::sql_trace 与物理算力拦截报错；管理员调试视图只认服务端令牌。"""
    coordinator = ChatStreamCoordinator()
    mock_executor = MagicMock()
    mock_snapshot = MagicMock()
    mock_snapshot.next = []
    mock_snapshot.values = {}
    mock_executor.aget_state = AsyncMock(return_value=mock_snapshot)

    err_output = "{'status': 'ERROR', 'error_message': '物理算力拦截: 在扫描 18GB 流水表执行 Discovery 任务时, 必须显式提供 setl_time'}"

    async def fake_stream_events(*args, **kwargs):
        yield {
            "event": "on_tool_start",
            "name": "execute_audit_sql",
            "metadata": {"langgraph_node": "DATA_EXPERT"},
            "data": {"input": {"sql": "SELECT * FROM fqz_all_yy_yd_1"}},
        }
        yield {
            "event": "on_tool_end",
            "name": "execute_audit_sql",
            "metadata": {"langgraph_node": "DATA_EXPERT"},
            "data": {"output": err_output},
        }
        yield {
            "event": "on_chat_model_stream",
            "name": "reporter_llm",
            "metadata": {"langgraph_node": "REPORTER"},
            "data": {"chunk": MagicMock(content="核查报告正文")},
        }

    mock_executor.astream_events = fake_stream_events
    mock_request = _audience_request(
        monkeypatch, admin=admin, headers={"X-User-Role": role_header} if role_header else None
    )
    mock_bg = MagicMock(spec=BackgroundTasks)

    with (
        patch("domains.hsa.api.hsa_stream_coordinator.get_graph_executor", return_value=(mock_executor, "default")),
        patch("app.core.memory.history.HistoryManager.get_history", return_value=[]),
        patch("app.core.memory.history.HistoryManager.save_turn"),
        patch("app.core.memory.history.HistoryManager.dump_debug_history"),
    ):
        chunks = [
            c
            async for c in coordinator.coordinate_stream(
                request=mock_request,
                background_tasks=mock_bg,
                session_id=f"sess-role-{'token' if admin else role_header or 'none'}",
                model_id="default",
                message="排查异常",
                stream_format="legacy",
            )
        ]

    full_text = "".join(chunks)
    assert "核查报告正文" in full_text
    if expect_trace:
        assert ":::sql_trace" in full_text
        assert "物理算力拦截" in full_text
    else:
        assert ":::sql_trace" not in full_text
        assert "物理算力拦截" not in full_text
        assert "18GB 流水表" not in full_text
        assert "[[[SQL:" not in full_text
