# tests/unit/test_resilient_chat_model.py
import pytest
import asyncio
from typing import List, Optional
from pydantic import ConfigDict
from langchain_core.language_models.chat_models import BaseChatModel
from langchain_core.messages import HumanMessage, AIMessage, BaseMessage
from langchain_core.outputs import ChatResult, ChatGeneration


class MockBaseChatModel(BaseChatModel):
    """用于测试的 Mock 底层 ChatModel"""
    response_text: str = "正常审计回复"
    fail_with_rate_limit: int = 0  # 失败次数
    fail_with_quota_error: bool = False
    fail_with_invalid_param: bool = False
    return_dict_content: bool = False
    call_count: int = 0

    model_config = ConfigDict(arbitrary_types_allowed=True)

    @property
    def _llm_type(self) -> str:
        return "mock-chat"

    def _generate(self, messages: List[BaseMessage], stop: Optional[List[str]] = None, **kwargs) -> ChatResult:
        self.call_count += 1
        if self.fail_with_invalid_param:
            raise ValueError("InvalidParameter: 消息顺序错误")
        if self.fail_with_quota_error:
            raise ValueError("quota_exceeded: 余额不足")
        if self.fail_with_rate_limit > 0:
            self.fail_with_rate_limit -= 1
            raise ValueError("429 rate limit exceeded")

        content = [{"type": "text", "text": self.response_text}] if self.return_dict_content else self.response_text
        msg = AIMessage(content=content)
        return ChatResult(generations=[ChatGeneration(message=msg)])

    async def _agenerate(self, messages: List[BaseMessage], stop: Optional[List[str]] = None, **kwargs) -> ChatResult:
        return self._generate(messages, stop=stop, **kwargs)


class MockUsageTracker:
    def _estimate_tokens(self, text: str) -> int:
        return max(1, len(str(text)) // 4)


class MockEndpointPoolManager:
    def __init__(self):
        self.failed_endpoints = []

    def record_failure(self, ep_id: str, err: str):
        self.failed_endpoints.append((ep_id, err))


@pytest.fixture(autouse=True)
def setup_container():
    from app.core.container import ServiceProvider
    mock_tracker = MockUsageTracker()
    mock_pool = MockEndpointPoolManager()
    ServiceProvider.override("usage_tracker", mock_tracker)
    ServiceProvider.override("endpoint_pool_manager", mock_pool)
    yield
    ServiceProvider.reset()
    from app.core.bootstrap import register_services

    register_services()


@pytest.mark.asyncio
async def test_resilient_model_normal_passthrough():
    from app.infra.enriched_llm import ResilientChatModel
    mock = MockBaseChatModel(response_text="查到 10 条分解住院记录")
    wrapper = ResilientChatModel(inner_model=mock, endpoint_id="test-node")

    res = await wrapper.ainvoke([HumanMessage(content="查询违规")])
    assert res.content == "查到 10 条分解住院记录"
    assert getattr(res, "usage_metadata", None) is not None
    assert res.usage_metadata["total_tokens"] > 0


@pytest.mark.asyncio
async def test_resilient_model_anti_chat_guard():
    from app.infra.enriched_llm import ResilientChatModel
    mock = MockBaseChatModel(response_text="你好，我是AI，很高兴为您服务！有什么可以帮您？")
    wrapper = ResilientChatModel(inner_model=mock, endpoint_id="test-chatty-node")

    with pytest.raises(ValueError, match="Chatty response detected"):
        await wrapper.ainvoke([HumanMessage(content="查询违规")])


@pytest.mark.asyncio
async def test_resilient_model_anti_chat_probe_exemption():
    from app.infra.enriched_llm import ResilientChatModel
    mock = MockBaseChatModel(response_text="你好，有什么可以帮您")
    wrapper = ResilientChatModel(inner_model=mock, endpoint_id="test-probe-node")

    # 探活消息 ping 应该被豁免
    res = await wrapper.ainvoke([HumanMessage(content="ping")])
    assert res.content == "你好，有什么可以帮您"


@pytest.mark.asyncio
async def test_resilient_model_rate_limit_retry():
    from app.infra.enriched_llm import ResilientChatModel
    # 模拟第 1 次 429，第 2 次成功
    mock = MockBaseChatModel(response_text="重试成功", fail_with_rate_limit=1)
    wrapper = ResilientChatModel(inner_model=mock, endpoint_id="test-retry-node", backoff_base=0.01)

    res = await wrapper.ainvoke([HumanMessage(content="查询")])
    assert res.content == "重试成功"
    assert mock.call_count == 2


@pytest.mark.asyncio
async def test_resilient_model_content_normalization():
    from app.infra.enriched_llm import ResilientChatModel
    mock = MockBaseChatModel(return_dict_content=True, response_text="归一化文本")
    wrapper = ResilientChatModel(inner_model=mock, endpoint_id="test-claude-node")

    res = await wrapper.ainvoke([HumanMessage(content="查询")])
    assert isinstance(res.content, str)
    assert res.content == "归一化文本"


def test_transitional_factory_functions():
    from app.infra.enriched_llm import (
        EnrichedChatOpenAI,
        EnrichedChatGoogleGenerativeAI,
        EnrichedChatAnthropic,
        ResilientChatModel
    )

    # 验证工厂函数返回 ResilientChatModel
    m1 = EnrichedChatOpenAI(model="gpt-4o", api_key="sk-fake", endpoint_id="ep-1")
    assert isinstance(m1, ResilientChatModel)
    assert m1.endpoint_id == "ep-1"

    m2 = EnrichedChatGoogleGenerativeAI(model="gemini-1.5-pro", google_api_key="fake-key", endpoint_id="ep-2")
    assert isinstance(m2, ResilientChatModel)
    assert m2.endpoint_id == "ep-2"

    m3 = EnrichedChatAnthropic(model_name="claude-3-5-sonnet-20241022", anthropic_api_key="fake-key", endpoint_id="ep-3")
    assert isinstance(m3, ResilientChatModel)
    assert m3.endpoint_id == "ep-3"


class KwargsCapturingChatModel(MockBaseChatModel):
    """记录底层 _generate 收到的 kwargs，用于验证 bind_tools 绑定的参数是否真正下发。"""
    seen_kwargs: dict = {}

    def bind_tools(self, tools, **kwargs):
        return self.bind(tools=tools, **kwargs)

    def _generate(self, messages, stop=None, **kwargs):
        self.seen_kwargs = dict(kwargs)
        return super()._generate(messages, stop=stop, **kwargs)


_TOOL = {"type": "function", "function": {"name": "f", "description": "d",
                                          "parameters": {"type": "object", "properties": {}}}}


@pytest.mark.asyncio
async def test_resilient_model_bind_tools_forwards_tools_async():
    """回归：bind_tools 后 tools 必须下发到底层模型 (BFCL 评测发现的静默丢参 bug)"""
    from app.infra.enriched_llm import ResilientChatModel
    mock = KwargsCapturingChatModel(response_text="ok")
    wrapper = ResilientChatModel(inner_model=mock, endpoint_id="test-tools-node").bind_tools([_TOOL])

    await wrapper.ainvoke([HumanMessage(content="查询违规")])
    assert mock.seen_kwargs.get("tools") == [_TOOL]


def test_resilient_model_bind_tools_forwards_tools_sync():
    from app.infra.enriched_llm import ResilientChatModel
    mock = KwargsCapturingChatModel(response_text="ok")
    wrapper = ResilientChatModel(inner_model=mock, endpoint_id="test-tools-node").bind_tools([_TOOL])

    wrapper.invoke([HumanMessage(content="查询违规")])
    assert mock.seen_kwargs.get("tools") == [_TOOL]


def test_resilient_model_exposes_inner_ls_params_even_when_bound():
    from langchain_openai import ChatOpenAI
    from app.infra.enriched_llm import ResilientChatModel

    inner = ChatOpenAI(model="gpt-4o-mini", api_key="sk-fake", temperature=0.2, max_tokens=512)
    wrapper = ResilientChatModel(inner_model=inner, endpoint_id="ep-openai")
    bound = wrapper.bind_tools([_TOOL])

    params = bound._get_ls_params()
    assert params.get("ls_provider") == "openai"
    assert params.get("ls_model_name") == "gpt-4o-mini"
    assert params.get("ls_temperature") == 0.2
    assert params.get("ls_max_tokens") == 512


@pytest.mark.asyncio
async def test_resilient_model_anti_chat_guard_includes_preview():
    from app.infra.enriched_llm import ResilientChatModel

    mock = MockBaseChatModel(response_text="你好，我是AI，很高兴为您服务！")
    wrapper = ResilientChatModel(inner_model=mock, endpoint_id="test-chatty-preview")

    with pytest.raises(ValueError) as exc_info:
        await wrapper.ainvoke([HumanMessage(content="查询违规")])
    assert "Chatty response detected from test-chatty-preview" in str(exc_info.value)
    assert "很高兴为您服务" in str(exc_info.value)


class ThinkingOverflowMockModel(MockBaseChatModel):
    """模拟思考型模型在低预算下仅返回 thinking 块 (且 stop_reason 丢失) 的行为"""
    budget_history: List[Optional[int]] = []
    always_overflow: bool = False

    def _generate(self, messages: List[BaseMessage], stop: Optional[List[str]] = None, **kwargs) -> ChatResult:
        self.call_count += 1
        max_tokens = kwargs.get("max_tokens")
        self.budget_history.append(max_tokens)
        if self.always_overflow or (max_tokens is not None and int(max_tokens) < 8192):
            msg = AIMessage(
                content=[{"type": "thinking", "thinking": "Long internal reasoning chain..."}],
                response_metadata={"model_provider": "anthropic"},
            )
            return ChatResult(generations=[ChatGeneration(message=msg)])
        msg = AIMessage(content="最终审计结论正文")
        return ChatResult(generations=[ChatGeneration(message=msg)])


@pytest.mark.asyncio
async def test_resilient_model_enforces_min_max_tokens_floor_and_preserves_on_bind_tools():
    from app.infra.enriched_llm import ResilientChatModel

    mock = KwargsCapturingChatModel(response_text="ok")
    wrapper = ResilientChatModel(inner_model=mock, endpoint_id="ep-floor", min_max_tokens=4096)

    # bind_tools + 紧预算 600 应被抬升至 4096
    bound_low = wrapper.bind_tools([_TOOL]).bind(max_tokens=600)
    await bound_low.ainvoke([HumanMessage(content="查询违规")])
    assert mock.seen_kwargs.get("max_tokens") == 4096
    assert mock.seen_kwargs.get("tools") == [_TOOL]

    # 高于下限的 6000 应原样保留
    bound_high = wrapper.bind_tools([_TOOL]).bind(max_tokens=6000)
    await bound_high.ainvoke([HumanMessage(content="查询违规")])
    assert mock.seen_kwargs.get("max_tokens") == 6000


@pytest.mark.asyncio
async def test_resilient_model_escalates_budget_once_on_thinking_overflow_without_stop_reason(monkeypatch):
    from app.infra.enriched_llm import ResilientChatModel

    mock_pool = MockEndpointPoolManager()
    monkeypatch.setattr("app.infra.enriched_llm.endpoint_pool_manager", mock_pool)

    mock = ThinkingOverflowMockModel()
    wrapper = ResilientChatModel(inner_model=mock, endpoint_id="ppio-premium")

    res = await wrapper.bind(max_tokens=600).ainvoke([HumanMessage(content="帮我筛一下慢病药重复开药")])
    assert res.content == "最终审计结论正文"
    assert mock.budget_history == [600, 8192]
    assert mock_pool.failed_endpoints == []


@pytest.mark.asyncio
async def test_resilient_model_classifies_persistent_thinking_overflow_even_without_stop_reason(monkeypatch):
    from app.infra.enriched_llm import ResilientChatModel

    mock_pool = MockEndpointPoolManager()
    monkeypatch.setattr("app.infra.enriched_llm.endpoint_pool_manager", mock_pool)

    mock = ThinkingOverflowMockModel(always_overflow=True)
    wrapper = ResilientChatModel(inner_model=mock, endpoint_id="ppio-premium")

    with pytest.raises(ValueError) as exc_info:
        await wrapper.bind(max_tokens=600).ainvoke([HumanMessage(content="帮我筛一下慢病药重复开药")])
    err_str = str(exc_info.value)
    assert "Thinking overflow" in err_str
    assert "thinking_len=" in err_str
    assert "Empty message content" not in err_str
    assert len(mock_pool.failed_endpoints) == 1
