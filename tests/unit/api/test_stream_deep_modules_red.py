"""
tests/unit/api/test_stream_deep_modules_red.py
=============================================
[TDD Red -> Green] 流式协议 SSE 帧封装与事件分发解耦测试：
1. StreamProtocolRenderer (3D UI 表现层协议帧生成与提取)
2. StreamCircuitBreaker (算力熔断异常分类自愈与降级文案)
3. 确保与 chat_stream.py 现有 Facade 的双向兼容性
"""

import pytest
from types import SimpleNamespace
from unittest.mock import MagicMock
from app.api.stream_protocol_renderer import StreamProtocolRenderer, extract_reasoning_and_content as renderer_extract
from app.api.stream_circuit_breaker import StreamCircuitBreaker


def test_stream_protocol_renderer_node_status():
    renderer = StreamProtocolRenderer()
    packets = renderer.render_node_status("DATA_EXPERT", "data_expert")
    assert any("[[[STATUS:正在数据外联专家" in p for p in packets)
    assert any("[[[MOVE:default.fqz_all_yy_yd_1]]]" in p for p in packets)


def test_stream_protocol_renderer_tool_start():
    renderer = StreamProtocolRenderer()
    inputs = {
        "sql": "SELECT psn_no, medfee_sumamt FROM fqz_all_yy_yd_1",
        "db_type": "clickhouse",
        "table_name": "archives",
    }
    packets = renderer.render_tool_start_events("execute_audit_sql", inputs)
    assert any("[[[MOVE:default.fqz_all_yy_yd_1]]]" in p for p in packets)
    assert any("[[[SQL:SELECT psn_no, medfee_sumamt FROM fqz_all_yy_yd_1]]]" in p for p in packets)
    assert any("[[[BOOKSHELF:default.fqz_all_yy_yd_1:psn_no,medfee_sumamt]]]" in p for p in packets)


def test_stream_protocol_renderer_extract_chunk():
    renderer = StreamProtocolRenderer()
    chunk_list = [
        {"type": "thought", "text": "思考中... "},
        {"type": "text", "text": "审计已完成"},
    ]
    # 推理块（thought / reasoning / thinking）不属于正文，由 egress.normalize 统一分离
    assert renderer.extract_chunk_text(chunk_list) == "审计已完成"
    assert renderer_extract(SimpleNamespace(content=chunk_list)) == ("思考中... ", "审计已完成")


def test_stream_circuit_breaker_handling():
    circuit_breaker = StreamCircuitBreaker()
    tracker = MagicMock()
    tracker.stats.daily_usage = {"qwen-plus": 120000}
    model_mgr = MagicMock()
    bg_tasks = MagicMock()

    # 403 限流 / 余额不足 -> 前端脱敏 + 追踪编号 + 触发熔断
    res = circuit_breaker.classify_and_render(
        err_msg="Error code: 403 - {'code': 403, 'reason': 'NOT_ENOUGH_BALANCE', 'message': 'not enough balance'}",
        resolved_id="qwen-plus",
        usage_tracker=tracker,
        model_manager=model_mgr,
        background_tasks=bg_tasks,
        run_id="01a240ce-fc78-7f61-96b0-0fa6f4b03c3a",
    )
    assert len(res) > 0
    joined = "".join(res)
    assert "暂时不可用" in joined
    assert "01a240ce" in joined
    assert "NOT_ENOUGH_BALANCE" not in joined
    assert "余额不足" not in joined
    assert "403" not in joined
    tracker.blacklist_model.assert_called_once()

    # 算力池降级链全灭 -> 前端脱敏，不泄露内部池名与算力枯竭原文
    tracker.reset_mock()
    res_pool = circuit_breaker.classify_and_render(
        err_msg="!!! [算力枯竭] 池 tier-1-chat 及其降级链已全部失效。",
        resolved_id="default",
        usage_tracker=tracker,
        model_manager=model_mgr,
        background_tasks=bg_tasks,
        run_id="01a240ce-fc78-7f61-96b0-0fa6f4b03c3a",
    )
    joined_pool = "".join(res_pool)
    assert "暂时不可用" in joined_pool
    assert "01a240ce" in joined_pool
    assert "tier-1-chat" not in joined_pool
    assert "算力枯竭" not in joined_pool
    tracker.blacklist_model.assert_not_called()

    # 通用兜底异常 -> 不透传原始 traceback/错误信息
    res_fallback = circuit_breaker.classify_and_render(
        err_msg="RuntimeError: internal secret traceback",
        resolved_id="default",
        usage_tracker=tracker,
        model_manager=model_mgr,
        background_tasks=bg_tasks,
        run_id="abcd1234-0000-0000-0000-000000000000",
    )
    joined_fallback = "".join(res_fallback)
    assert "暂时不可用" in joined_fallback
    assert "abcd1234" in joined_fallback
    assert "internal secret traceback" not in joined_fallback
