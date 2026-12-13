import pytest
from unittest.mock import AsyncMock, MagicMock, patch
from langchain_core.messages import HumanMessage, AIMessage, SystemMessage
from app.core.llm_provider import LLMProvider


def test_resolve_tier_id():
    """测试逻辑层级到物理模型 ID 的映射"""
    provider = LLMProvider()
    with patch.dict("os.environ", {"HEAVY_MODEL": "custom-heavy", "LIGHT_MODEL": "custom-light"}):
        assert provider._resolve_tier_id("HEAVY") == "custom-heavy"
        assert provider._resolve_tier_id("LIGHT") == "custom-light"


def test_extract_last_user_message():
    """测试从复杂对话历史中提取最后一条用户提问"""
    provider = LLMProvider()
    messages = [
        SystemMessage(content="系统提示"),
        HumanMessage(content="第一个问题"),
        AIMessage(content="第一个回答"),
        ("human", "第二个问题（tuple格式）"),
        AIMessage(content="第二个回答"),
    ]
    extracted = provider._extract_last_user_message(messages)
    assert extracted == "第二个问题（tuple格式）"


@pytest.mark.asyncio
async def test_enrich_context_skipped_for_light_roles():
    """测试非 planner/coder 角色不会执行沉重的上下文增强流水线"""
    provider = LLMProvider()
    messages = [HumanMessage(content="统计违规总金额")]
    state = {"current_turn_query": "统计违规总金额", "metadata": {}}
    
    # 针对 reporter 角色，直接原样返回历史
    enriched = await provider._enrich_context_if_needed("reporter", messages, state)
    assert enriched == messages


@pytest.mark.asyncio
async def test_execute_model_call_non_streaming():
    """测试 _execute_model_call 在普通调用分支下的正确执行与解包"""
    provider = LLMProvider()
    mock_llm = MagicMock()
    mock_llm.streaming = False
    mock_llm.ainvoke = AsyncMock(return_value=AIMessage(content="[LLM响应] 审计完成"))
    
    messages = [HumanMessage(content="你好")]
    obs_config = {}
    
    response = await provider._execute_model_call(mock_llm, messages, obs_config)
    assert response.content == "[LLM响应] 审计完成"
    mock_llm.ainvoke.assert_awaited_once_with(messages, config=obs_config)


@pytest.mark.asyncio
async def test_execute_model_call_streaming():
    """测试 _execute_model_call 在流式调用分支下的累加拼合"""
    provider = LLMProvider()
    mock_llm = MagicMock()
    mock_llm.streaming = True
    
    async def fake_astream(msgs, config=None):
        yield AIMessage(content="第一段")
        yield AIMessage(content="第二段")
    
    mock_llm.astream = fake_astream
    messages = [HumanMessage(content="你好")]
    obs_config = {}
    
    response = await provider._execute_model_call(mock_llm, messages, obs_config)
    assert response.content == "第一段第二段"


@pytest.mark.asyncio
async def test_chat_retry_advances_retry_count_and_preserves_max_tokens():
    """验证 LLMProvider.chat 异常重试时递增 retry_count 寻址且保留 max_tokens 预算"""
    provider = LLMProvider()
    bound_calls = []

    def make_fake_llm(name):
        llm = MagicMock()
        llm.streaming = False

        def _bind(**kwargs):
            bound_calls.append((name, kwargs))
            return llm

        llm.bind = _bind
        return llm

    llm_first = make_fake_llm("ep-primary")
    llm_second = make_fake_llm("ep-fallback")

    get_llm_mock = AsyncMock(side_effect=[(llm_first, "ep-primary"), (llm_second, "ep-fallback")])
    exec_mock = AsyncMock(side_effect=[RuntimeError("transient failure"), AIMessage(content="ok")])

    with patch("app.core.llm_provider.model_manager.get_llm_by_role", get_llm_mock), \
         patch.object(provider, "_execute_model_call", exec_mock), \
         patch("app.core.llm_provider.build_obs_config", return_value={}), \
         patch("app.core.llm_provider.usage_tracker.record_usage"), \
         patch("app.core.llm_provider.memory_hub.store_working"):
        resp = await provider.chat(
            role="coder",
            messages=[HumanMessage(content="test")],
            state={"retry_count": 0, "session_id": "s1"},
            max_tokens=4096,
        )

    assert resp.content == "ok"
    assert get_llm_mock.await_args_list[0].kwargs["retry_count"] == 0
    assert get_llm_mock.await_args_list[1].kwargs["retry_count"] == 1
    assert ("ep-primary", {"max_tokens": 4096}) in bound_calls
    assert ("ep-fallback", {"max_tokens": 4096}) in bound_calls
