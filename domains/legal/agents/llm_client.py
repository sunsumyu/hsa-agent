"""
domains/legal/agents/llm_client.py
==================================
法律智能体统一 LLM 调用封装（委托至项目 model_manager 算力池）。
提供超时保护、结构化 JSON 提取、Token 用量采集与优雅降级能力：
当无可用模型或调用异常时返回 None，由上层 Agent 自动回退至确定性规则。
"""

from __future__ import annotations

import asyncio
import json
import os
import re
from typing import Any, Dict, Optional, Tuple
from loguru import logger

DEFAULT_JSON_TIMEOUT = float(os.getenv("LEGAL_LLM_JSON_TIMEOUT", "20.0"))
DEFAULT_TEXT_TIMEOUT = float(os.getenv("LEGAL_LLM_TEXT_TIMEOUT", "35.0"))
DEFAULT_MAX_INPUT_TOKENS = int(os.getenv("LEGAL_LLM_MAX_INPUT_TOKENS", "12000"))


def _enforce_input_token_budget(
    system_prompt: str,
    user_prompt: str,
    max_input_tokens: int = DEFAULT_MAX_INPUT_TOKENS,
) -> Tuple[str, bool]:
    """对输入 Prompt 执行确定性 Token 预算硬保护，超限时保留首尾核心语义并截断中间。"""
    from app.core.context.turn_history_compactor import estimate_tokens

    sys_tokens = estimate_tokens(system_prompt)
    user_tokens = estimate_tokens(user_prompt)
    if sys_tokens + user_tokens <= max_input_tokens:
        return user_prompt, False

    user_budget = max(200, max_input_tokens - sys_tokens)
    ratio = user_budget / max(user_tokens, 1)
    target_chars = max(300, int(len(user_prompt) * ratio * 0.92))
    marker = "\n\n...[内容超预算已截断，请按需翻页查询]...\n\n"
    usable_chars = max(120, target_chars - len(marker))
    head_len = int(usable_chars * 0.7)
    tail_len = max(40, usable_chars - head_len)
    trimmed = f"{user_prompt[:head_len].rstrip()}{marker}{user_prompt[-tail_len:].lstrip()}"

    while estimate_tokens(trimmed) > user_budget and len(trimmed) > len(marker) + 80:
        head_len = max(60, int(head_len * 0.85))
        tail_len = max(30, int(tail_len * 0.85))
        trimmed = f"{user_prompt[:head_len].rstrip()}{marker}{user_prompt[-tail_len:].lstrip()}"

    logger.warning(
        f"[LegalLLM] 输入超预算已安全截断: {sys_tokens + user_tokens} -> {sys_tokens + estimate_tokens(trimmed)} tokens (limit={max_input_tokens})"
    )
    return trimmed, True


def _degraded_usage(reason: str) -> Dict[str, Any]:
    return {
        "model_id": "rule-fallback",
        "prompt": 0,
        "completion": 0,
        "degraded": True,
        "degrade_reason": reason,
    }


def _extract_json_block(raw: str) -> Optional[Dict[str, Any]]:
    text = raw.strip()
    if not text:
        return None
    fenced = re.search(r"```(?:json)?\s*(\{.*?\})\s*```", text, re.DOTALL)
    if fenced:
        text = fenced.group(1)
    else:
        brace = re.search(r"\{.*\}", text, re.DOTALL)
        if brace:
            text = brace.group(0)
    try:
        parsed = json.loads(text)
        return parsed if isinstance(parsed, dict) else None
    except Exception:
        return None


def _extract_usage(response: Any, model_id: str) -> Dict[str, Any]:
    meta = getattr(response, "usage_metadata", None) or {}
    if isinstance(meta, dict):
        prompt = int(meta.get("input_tokens", 0) or meta.get("prompt_tokens", 0) or 0)
        completion = int(meta.get("output_tokens", 0) or meta.get("completion_tokens", 0) or 0)
    else:
        prompt, completion = 0, 0
    return {"model_id": model_id, "prompt": prompt, "completion": completion}


async def ainvoke_legal_json(
    system_prompt: str,
    user_prompt: str,
    *,
    timeout: Optional[float] = None,
    config: Optional[Any] = None,
) -> Tuple[Optional[Dict[str, Any]], Dict[str, Any]]:
    """调用 LLM 并解析为 JSON dict；失败返回 (None, degraded_usage)。"""
    eff_timeout = DEFAULT_JSON_TIMEOUT if timeout is None else timeout
    text, usage = await ainvoke_legal_text(system_prompt, user_prompt, timeout=eff_timeout, config=config)
    if not text:
        return None, usage
    parsed = _extract_json_block(text)
    if parsed is None:
        logger.warning("[LegalLLM] 响应未能解析为合法 JSON，将触发确定性回退")
        return None, _degraded_usage("json_parse_error")
    return parsed, usage


def _resolve_legal_obs_config(llm: Any, explicit_config: Optional[Any]) -> Optional[Any]:
    """Attach observability config for standalone Runnable calls while preserving active parent traces."""
    if explicit_config is not None:
        return explicit_config
    try:
        from langchain_core.runnables import Runnable
        from langchain_core.runnables.config import var_child_runnable_config
        from app.core.observability import build_obs_config

        if not isinstance(llm, Runnable):
            return None
        if var_child_runnable_config.get() is not None:
            return None
        return build_obs_config(None, "legal_llm", {"session_id": "legal"})
    except Exception:
        return None


async def ainvoke_legal_text(
    system_prompt: str,
    user_prompt: str,
    *,
    timeout: Optional[float] = None,
    config: Optional[Any] = None,
) -> Tuple[Optional[str], Dict[str, Any]]:
    """调用 LLM 并返回纯文本及用量元数据；失败返回 (None, degraded_usage)。"""
    eff_timeout = DEFAULT_TEXT_TIMEOUT if timeout is None else timeout
    try:
        from langchain_core.messages import HumanMessage, SystemMessage
        from app.infra.model_manager import model_manager
        from domains.legal.security.pii_guard import legal_pii_guard

        llm = None
        model_id = "unknown"
        for req_tools in (True, False):
            try:
                llm, model_id = model_manager.get_adaptive_llm(require_tools=req_tools)
                if llm is not None:
                    break
            except Exception as exc:
                logger.debug(f"[LegalLLM] 获取算力池模型跳过 (require_tools={req_tools}): {exc}")
                continue
        if llm is None:
            return None, _degraded_usage("no_available_model")

        guarded_prompt, was_truncated = _enforce_input_token_budget(system_prompt, user_prompt)
        pii_enabled = os.getenv("LEGAL_ENABLE_PII_GUARD", "1") != "0"
        safe_user_prompt, pii_map = (
            legal_pii_guard.redact(guarded_prompt) if pii_enabled else (guarded_prompt, {})
        )
        messages = [SystemMessage(content=system_prompt), HumanMessage(content=safe_user_prompt)]
        eff_config = _resolve_legal_obs_config(llm, config)
        coro = llm.ainvoke(messages, config=eff_config) if eff_config is not None else llm.ainvoke(messages)
        resp = await asyncio.wait_for(coro, timeout=eff_timeout)
        content = getattr(resp, "content", "")
        if isinstance(content, list):
            content = "".join(
                str(part.get("text", "")) if isinstance(part, dict) else str(part)
                for part in content
            )
        text = str(content).strip()
        if not text:
            return None, _degraded_usage("empty_response")
        if pii_map:
            text = legal_pii_guard.restore(text, pii_map)
        usage = _extract_usage(resp, model_id)
        usage["degraded"] = False
        usage["pii_redacted_count"] = len(pii_map)
        usage["input_truncated"] = was_truncated
        if usage["prompt"] > 0 or usage["completion"] > 0:
            try:
                from app.infra.usage_tracker import usage_tracker

                usage_tracker.record_usage(model_id, usage["prompt"], usage["completion"])
            except Exception as rec_exc:
                logger.debug(f"[LegalLLM] usage_tracker 记账跳过: {rec_exc}")
        return text, usage
    except asyncio.TimeoutError:
        logger.warning(f"[LegalLLM] 调用超时 ({eff_timeout}s)，已安全回退确定性规则")
        return None, _degraded_usage(f"timeout_{eff_timeout}s")
    except Exception as e:
        logger.warning(f"[LegalLLM] 调用异常，已安全回退: {e}")
        return None, _degraded_usage(type(e).__name__)
