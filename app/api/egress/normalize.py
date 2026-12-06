"""
app/api/egress/normalize.py
===========================
[出口门禁] 模型输出归一化：推理与正文分离的唯一入口

不同厂商把思维链放在不同位置（additional_kwargs.reasoning_content / thinking、
content 列表中的 thinking / reasoning / thought 块）。归一化之前，列表里的推理块
会被当作正文并入交付内容；此处统一拆成 (reasoning, content)，下游只认这两个字段。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Tuple

_REASONING_KW_KEYS = ("reasoning_content", "reasoning", "thinking")
_REASONING_BLOCK_TYPES = frozenset({"thinking", "reasoning", "thought"})
# 推理块的载荷键：Anthropic / OpenAI 兼容格式把推理文本放在 text，国产厂商多放在同名键
_REASONING_VALUE_KEYS = ("thinking", "reasoning", "thought", "text")


@dataclass(frozen=True)
class NormalizedChunk:
    reasoning: str = ""
    content: str = ""


def _as_text(value: Any) -> str:
    if isinstance(value, str):
        return value
    if value is None or isinstance(value, (dict, list)):
        return ""
    return str(value)


def _split_content(content: Any) -> Tuple[str, str]:
    """任意形态的 content → (正文, 推理)。"""
    if content is None:
        return "", ""
    if isinstance(content, str):
        return content, ""
    if isinstance(content, dict):
        block_type = content.get("type")
        if block_type in _REASONING_BLOCK_TYPES:
            return "", "".join(_as_text(content.get(key)) for key in _REASONING_VALUE_KEYS)
        if block_type == "text" or "text" in content:
            return _as_text(content.get("text")), ""
        for key in _REASONING_VALUE_KEYS[:-1]:  # {"thought": "..."} 形态的推理块（text 已在上方按正文处理）
            if key in content:
                return "", _as_text(content.get(key))
        return "", ""
    if isinstance(content, list):
        texts, reasoning = [], []
        for item in content:
            if not isinstance(item, dict):  # 内容块列表内只认块字典；裸字符串等未知形态按原契约忽略
                continue
            item_text, item_reasoning = _split_content(item)
            texts.append(item_text)
            reasoning.append(item_reasoning)
        return "".join(texts), "".join(reasoning)
    return "", ""


def normalize_model_chunk(chunk: Any) -> NormalizedChunk:
    """流式片段 → (reasoning, content)，覆盖全部已知厂商形态。"""
    additional_kwargs = getattr(chunk, "additional_kwargs", None)
    reasoning = "".join(
        _as_text(additional_kwargs.get(key)) for key in _REASONING_KW_KEYS
    ) if isinstance(additional_kwargs, dict) else ""
    content, block_reasoning = _split_content(getattr(chunk, "content", None))
    return NormalizedChunk(reasoning=reasoning + block_reasoning, content=content)


def normalize_content(content: Any) -> str:
    """任意形态的 content → 仅正文（推理块不属于交付内容）。"""
    return _split_content(content)[0]


def normalize_message_text(message: Any) -> str:
    """完整消息 → 仅正文（推理块不进入交付内容与历史）。"""
    return normalize_content(getattr(message, "content", None))
