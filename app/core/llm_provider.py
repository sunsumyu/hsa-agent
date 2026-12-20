"""
app/core/llm_provider.py
========================
[V150.0] 工业级模型供应层 (Unified LLM Provider)

负责：
1. 统一接口：封装不同角色的 LLM 调用逻辑。
2. 自动中间件：内置计费追踪 (UsageTracker)、可观测性 (Langfuse) 和自愈重试。
3. 提示词增强：自动从 CognitiveMemory 注入历史经验上下文。
"""

from typing import Dict, Any, List, Optional, Union
from loguru import logger
from langchain_core.messages import BaseMessage, SystemMessage, AIMessage, HumanMessage, ToolMessage
from langchain_core.runnables import RunnableConfig
import time

from app.infra.model_manager import model_manager
from app.infra.usage_tracker import usage_tracker
from app.core.observability import build_obs_config
from app.core.memory.manager import memory_hub

class LLMProvider:
    """统一工业级大模型供应门面：解耦上层智能体与底层算力池、上下文治理、遥测和重试细节。"""

    def __init__(self):
        """初始化默认兜底模型标识。"""
        self.default_model = "doubao-pro-32k"

    def _bind_llm_options(
        self,
        llm: Any,
        tools: Optional[List[Any]],
        max_tokens_val: Any,
    ) -> Any:
        """按需为底层 LangChain ChatModel 绑定工具定义（`bind_tools`）与输出 Token 预算上限。"""
        if tools:
            llm = llm.bind_tools(tools)
        if max_tokens_val:
            llm = llm.bind(max_tokens=int(max_tokens_val))
        return llm

    def _finalize_llm_response(
        self,
        role: str,
        response: Any,
        actual_model_id: str,
        messages: List[BaseMessage],
        session_id: str,
        latency_ms: float,
    ) -> Any:
        """后置收尾：记录 Token 用量与延迟、向消息写入可溯源审计元数据、并同步写入工作记忆。"""
        self._record_usage(role, response, actual_model_id, messages, latency_ms=latency_ms)
        if hasattr(response, "additional_kwargs"):
            response.additional_kwargs.update({
                "audit_latency_ms": latency_ms,
                "audit_model_id": actual_model_id,
                "audit_role": role,
                "audit_timestamp": time.time(),
            })
        memory_hub.store_working(f"llm:{session_id}", getattr(response, "content", str(response)))
        return response

    _CORE_DIALOGUE_ROLES = frozenset({"io_router", "planner_light", "planner_heavy", "coder", "reporter"})
    _MAX_SESSION_ROOT_MODELS = 2000

    def _build_routing_config(
        self,
        config: Optional[Dict[str, Any]],
        session_id: str,
        messages: List[Any],
    ) -> Dict[str, Any]:
        """Inject session root_model, estimated history_tokens, and complexity into routing config."""
        base = dict(config or {})
        conf = dict(base.get("configurable") or {})

        root_cache = getattr(self, "_session_root_models", None)
        if root_cache is None:
            root_cache = {}
            self._session_root_models = root_cache

        if not conf.get("root_model") and session_id in root_cache:
            conf["root_model"] = root_cache[session_id]

        if conf.get("history_tokens") is None and messages:
            total_chars = sum(len(str(getattr(m, "content", m) or "")) for m in messages)
            conf["history_tokens"] = int(total_chars * 0.6)

        if not conf.get("complexity") and messages:
            last_text = str(getattr(messages[-1], "content", messages[-1]) or "")
            try:
                from app.infra.complexity_classifier import ComplexityClassifier
                conf["complexity"] = ComplexityClassifier.classify(last_text)
            except Exception as exc:
                logger.debug(f"[LLMProvider] Complexity classify skipped: {exc}")

        if not conf.get("effort_level"):
            try:
                from app.core.context.context import effort_level_context
                ctx_effort = effort_level_context.get()
                if ctx_effort:
                    conf["effort_level"] = ctx_effort
            except Exception as exc:
                logger.debug(f"[LLMProvider] effort_level_context lookup skipped: {exc}")

        base["configurable"] = conf
        return base

    def _remember_root_model(self, role: str, session_id: str, model_id: str) -> None:
        """Only core dialogue roles update the session root model (critics/judges never hijack prefix)."""
        if role not in self._CORE_DIALOGUE_ROLES or not session_id or not model_id:
            return
        root_cache = getattr(self, "_session_root_models", None)
        if root_cache is None:
            root_cache = {}
            self._session_root_models = root_cache
        if len(root_cache) >= self._MAX_SESSION_ROOT_MODELS and session_id not in root_cache:
            root_cache.pop(next(iter(root_cache)))
        root_cache[session_id] = model_id

    async def chat(
        self,
        role: str,
        messages: List[BaseMessage],
        config: Optional[RunnableConfig] = None,
        state: Optional[Dict[str, Any]] = None,
        tools: Optional[List[Any]] = None,
        temperature: float = 0.0,
        **kwargs,
    ) -> Any:
        """[V168.0] 统一异步对话调用入口：串联路由寻址、上下文治理、协议净化与 3 次自动换绑重试。

        流程：
        1. 通过 `model_manager.get_llm_by_role` 获取绑定当前角色算力池的主模型与降级链；
        2. 对 `planner_heavy`/`coder` 角色运行 GSSC 上下文治理流水线；
        3. 绑定工具与 `max_tokens`，调用 `sanitize_dialogue_protocol` 修复非法消息序列；
        4. 最多尝试 3 次调用，失败后自动重新寻址换绑其他可用端点重试，成功则执行用量与记忆收尾。
        """
        from app.core.protocol.dialogue_sanitizer import sanitize_dialogue_protocol

        conf = (config or {}).get("configurable", {})
        model_id = conf.get("model_id") or kwargs.get("model_id") or self.default_model
        if model_id in ("HEAVY", "LIGHT"):
            model_id = self._resolve_tier_id(model_id)
        logger.info(f"🤖 [LLMProvider] 正在调用模型: {model_id} (Role: {role})")

        retry_count = state.get("retry_count", 0) if state else 0
        session_id = state.get("session_id", "default") if state else "default"
        routing_config = self._build_routing_config(config, session_id, messages)
        llm, actual_model_id = await model_manager.get_llm_by_role(role, retry_count=0, config=routing_config)
        messages = await self._enrich_context_if_needed(role, messages, state)
        llm = self._bind_llm_options(llm, tools, kwargs.get("max_tokens"))
        obs_config = build_obs_config(config, role, state or {})
        messages = sanitize_dialogue_protocol(messages)

        start_time = time.time()
        max_attempts = 3
        for attempt in range(max_attempts):
            try:
                chain_desc = ", ".join(
                    f"{getattr(m, 'type', m.__class__.__name__)}(has_tc={bool(getattr(m, 'tool_calls', None))})"
                    for m in messages
                )
                logger.info(f"🐛 [LLM Debug] 消息链结构: {chain_desc}")
                response = await self._execute_model_call(llm, messages, obs_config)
                latency_ms = (time.time() - start_time) * 1000
                self._remember_root_model(role, session_id, actual_model_id)
                return self._finalize_llm_response(role, response, actual_model_id, messages, session_id, latency_ms)
            except Exception as exc:
                logger.error(f"❌ [LLMProvider] 调用失败 ({role} | {actual_model_id}): {exc}")
                if attempt >= max_attempts - 1:
                    logger.error("💥 [LLMProvider] 算力池彻底枯竭或网络瘫痪，放弃重试。")
                    raise exc
                logger.warning(f"🔄 [LLMProvider] 正在尝试重新寻址并重试 (Attempt {attempt + 1}/{max_attempts})...")
                llm, actual_model_id = await model_manager.get_llm_by_role(
                    role, retry_count=retry_count + attempt + 1, config=routing_config
                )
                llm = self._bind_llm_options(llm, tools, kwargs.get("max_tokens"))

    async def _enrich_context_if_needed(
        self, 
        role: str, 
        messages: List[BaseMessage], 
        state: Optional[Dict[str, Any]]
    ) -> List[BaseMessage]:
        """
        [Context Engineering] 运行工业级 GSSC 上下文治理流水线。
        仅针对需要外部事实经验与物理库表结构(DDL)的代码生成与复杂规划角色。
        """
        if role not in ["planner_heavy", "coder"] or not state:
            return messages

        user_input = (
            state.get("current_turn_query") 
            or self._extract_last_user_message(messages) 
            or (state.get("metadata") or {}).get("user_question")
        )
        if not user_input:
            return messages

        from app.infra.endpoint_pool_manager import endpoint_pool_manager
        from app.core.schemas import RoleConfigV2
        from app.core.context.context_builder import ContextBuilder

        role_cfg = endpoint_pool_manager.roles.get(role)
        if not role_cfg:
            role_cfg = RoleConfigV2(pool="tier-1-chat", max_input_tokens=4000, max_output_tokens=2000)

        metadata = dict(state.get("metadata") or {})
        if "target_tables" not in metadata and state.get("target_tables"):
            metadata["target_tables"] = state.get("target_tables")

        builder = ContextBuilder(role_cfg)
        return await builder.build_optimal_context(
            user_query=user_input,
            history=messages,
            metadata=metadata
        )

    async def _execute_model_call(
        self, 
        llm: Any, 
        messages: List[BaseMessage], 
        obs_config: Any
    ) -> AIMessage:
        """
        执行模型物理调用（适配 streaming 与 非流式），并解包 Response Content。
        """
        from app.core.protocol.dialogue_sanitizer import unpack_response_content

        if getattr(llm, "streaming", False):
            chunks = []
            async for chunk in llm.astream(messages, config=obs_config):
                chunks.append(chunk)
            if chunks:
                response = chunks[0]
                for chunk in chunks[1:]:
                    try:
                        response = response + chunk
                    except Exception as exc:
                        logger.debug(f"[LLMProvider] stream chunk merge fallback: {exc}")
                # 严防普通 Message 相加被 LangChain 重载退化为 ChatPromptTemplate
                if not isinstance(response, BaseMessage):
                    combined_content = "".join(str(getattr(c, "content", "") or "") for c in chunks)
                    response = AIMessage(content=combined_content)
            else:
                response = AIMessage(content="")
        else:
            response = await llm.ainvoke(messages, config=obs_config)


        response.content = unpack_response_content(
            response.content,
            has_tool_calls=bool(getattr(response, "tool_calls", None))
        )
        return response


    def _resolve_tier_id(self, tier: str) -> str:
        """将逻辑层级映射为物理模型 ID (从配置中心/环境变量读取)"""
        import os
        if tier == "HEAVY":
            return os.getenv("HEAVY_MODEL", "doubao-pro-32k")
        return os.getenv("LIGHT_MODEL", "doubao-smart") # 默认 Lite 模型

    def _extract_last_user_message(self, messages: List[Union[BaseMessage, tuple]]) -> str:
        """逆序提取消息列表中的最后一条用户提问文本，兼容 BaseMessage 与 `(role, text)` 元组格式。"""
        for msg in reversed(messages):
            if hasattr(msg, "type") and msg.type == "human":
                return str(msg.content)
            elif isinstance(msg, tuple) and len(msg) == 2 and msg[0] == "human":
                return str(msg[1])
        return ""

    def _record_usage(self, role: str, response: Any, model_id: str, messages: List[Union[BaseMessage, tuple]], latency_ms: float = 0):
        """提取响应中的 input/output token 统计并上报 `usage_tracker` 进行滑动窗口计费与稳定性追踪。"""
        usage = getattr(response, "usage_metadata", {})
        if not usage and hasattr(response, "response_metadata"):
            usage = response.response_metadata.get("token_usage", {})
        
        in_t = usage.get("input_tokens", usage.get("prompt_tokens", 0))
        out_t = usage.get("output_tokens", usage.get("completion_tokens", 0))
        cached_t = (
            usage.get("cache_read_input_tokens")
            or (usage.get("input_token_details") or {}).get("cache_read")
            or (usage.get("prompt_tokens_details") or {}).get("cached_tokens")
            or 0
        )
        if cached_t and in_t:
            logger.info(f"⚡ [PromptCache] {model_id} ({role}) 命中缓存 {cached_t}/{in_t} ({cached_t / in_t:.1%})")
        
        # 防御性提取 Prompt 文本
        prompt_text = ""
        if messages:
            last_msg = messages[-1]
            if hasattr(last_msg, "content"):
                prompt_text = str(last_msg.content)
            elif isinstance(last_msg, tuple) and len(last_msg) == 2:
                prompt_text = str(last_msg[1])
            else:
                prompt_text = str(last_msg)
        
        usage_tracker.record_usage(
            model_id,
            in_t,
            out_t,
            prompt=prompt_text,
            response_text=str(getattr(response, "content", "")),
            latency_ms=latency_ms,
            cached_input_tokens=int(cached_t or 0),
        )

# Backward-compatible alias, delegates to DI container
from app.core.container import LazyProxy

llm_provider = LazyProxy("llm_provider")
