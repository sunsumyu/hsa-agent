"""
domains/hsa/agents/reflection_agent.py
======================================
[V150.0 / SPEC-227 / Matt Pocock Deep Module] 审计反思智能体 (Critic Agent)

合并职责（Category 1 纯内存策略与上下文组装 + Critic 自愈调度）：
1. ``ReflectionDiagnosticPolicy``：重试计数、逃生舱熔断与 Badcase 信号记录
2. ``ReflectionPromptAssembler``：消解命题提取、数据截断治理与 Critic 消息组装
3. ``AuditReflectionAgent``：对外唯一门面 ``reflect(state, config)``
"""

from __future__ import annotations

from typing import Any, Dict, List, Mapping, Optional

from langchain_core.messages import AIMessage, BaseMessage
from loguru import logger

from app.core.prompts import CRITIC_PROMPT
from app.core.sql_evidence_resolver import resolve_user_query


class ReflectionDiagnosticPolicy:
    """反思与诊断策略：封装逃生舱熔断与受限报告生成规则。"""

    DEFAULT_ESCAPE_HATCH_PROMPT = (
        "⚠️ [系统提示：已进入降级报告模式]\n"
        "经过多次尝试，系统未能取得有效核查结果。\n"
        "请直接输出「受限核查报告」：仅客观说明本次核查未完成且不代表合规，"
        "严禁向用户暴露内部 SQL、表结构、错误堆栈或风控拦截细节。"
    )

    def __init__(self, max_retries: int = 3):
        self.max_retries = max_retries

    def is_escape_hatch_triggered(self, retry_count: int) -> bool:
        """当重试次数达到上限前一轮或已超上限时，触发逃生舱"""
        return retry_count >= self.max_retries - 1

    def generate_escape_hatch_message(
        self,
        custom_prompt: Optional[str] = None,
        *,
        question: str = "",
        session_id: str = "",
        trace_id: str = "",
        sql: str = "",
    ) -> AIMessage:
        """生成标准逃生舱提示消息，并在提供原始问题时自动留存 Badcase 信号。"""
        content = custom_prompt or self.DEFAULT_ESCAPE_HATCH_PROMPT
        logger.warning("🛑 [DiagnosticPolicy] 达到重试上限，激活逃生舱降级机制。")
        if question:
            from app.core.evaluation.badcase_collector import badcase_collector

            badcase_collector.record(
                "ESCAPE_HATCH_TRIGGERED",
                question,
                session_id=session_id,
                trace_id=trace_id,
                sql=sql,
                detail="Reflection retries exhausted; escape hatch triggered",
            )
        return AIMessage(content=content)


class ReflectionPromptAssembler:
    """反思 Prompt 装配器：负责反思消息上下文组装与数据截断治理。"""

    def __init__(self, max_raw_data_chars: int = 1000, max_context_messages: int = 2):
        self.max_raw_data_chars = max_raw_data_chars
        self.max_context_messages = max_context_messages

    def assemble_critic_messages(self, state: Mapping[str, Any]) -> List[BaseMessage]:
        all_msgs = state.get("messages", [])
        original_q = (
            resolve_user_query(
                state,
                messages=all_msgs,
                max_chars=300,
                fallback_keys=["user_prompt", "user_query", "human_input", "question"],
            )
            or "未获取到原始问题"
        )
        critic_msgs = (
            all_msgs[-self.max_context_messages:]
            if len(all_msgs) > self.max_context_messages
            else all_msgs
        )
        raw_data = str(state.get("raw_data") or "无数据")
        truncated_raw_data = raw_data[: self.max_raw_data_chars]

        return CRITIC_PROMPT.format_messages(
            original_question=original_q,
            methodology=state.get("methodology", "未定义协议"),
            raw_data=truncated_raw_data,
            error_log=state.get("error_log", "无报错日志"),
            messages=critic_msgs,
        )


class AuditReflectionAgent:
    """审计反思智能体门面：聚合反思策略与上下文装配器，执行大模型自纠偏诊断。"""

    def __init__(
        self,
        max_retries: int = 3,
        diagnostic_policy: Optional[ReflectionDiagnosticPolicy] = None,
        prompt_assembler: Optional[ReflectionPromptAssembler] = None,
    ):
        self.max_retries = max_retries
        self.policy = diagnostic_policy or ReflectionDiagnosticPolicy(max_retries=max_retries)
        self.assembler = prompt_assembler or ReflectionPromptAssembler()

    async def reflect(self, state: Dict[str, Any], config: Any) -> Dict[str, Any]:
        """执行执行偏差诊断与自愈指令生成。"""
        retry = state.get("retry_count", 0)
        logger.warning(f"🕵️ [ReflectionAgent] 正在诊断执行偏差... (尝试 {retry}/{self.max_retries})")

        original_error = str(state.get("error_log") or "").strip()

        if self.policy.is_escape_hatch_triggered(retry):
            response = self.policy.generate_escape_hatch_message()
            feedback = str(response.content)
        elif "【SQL 逻辑审查拦截】" in original_error:
            from langchain_core.messages import AIMessage

            logger.info("⚡ [ReflectionAgent] 命中确定性 AST 逻辑审查拦截，0ms 原样直传精确纠偏指令（免除冗余 Critic LLM 税）")
            feedback = original_error
            response = AIMessage(content=f"[CRITIC 反馈] {feedback}")
        else:
            from app.core.llm_provider import llm_provider
            import re

            messages = self.assembler.assemble_critic_messages(state)
            response = await llm_provider.chat(
                role="critic",
                messages=messages,
                config=config,
                state=state,
            )
            cleaned = re.sub(r"<tool_call>[\s\S]*?(?:</tool_call>|$)", "", str(response.content or "")).strip()
            if original_error and original_error not in cleaned:
                feedback = f"{original_error}\n{cleaned}".strip() if cleaned else original_error
            else:
                feedback = cleaned or original_error
            response.content = feedback
        if hasattr(response, "additional_kwargs") and isinstance(response.additional_kwargs, dict):
            response.additional_kwargs["is_critic_feedback"] = True

        logger.info(f"💡 [ReflectionAgent] 诊断建议: {feedback[:100]}...")

        return {
            "error_log": f"[CRITIC 反馈] {feedback}",
            "messages": [response],
            "retry_count": retry + 1,
        }


reflection_agent = AuditReflectionAgent()
