"""
app/core/memory/layered_context.py
==================================
双层上下文刷新节奏控制器（借鉴 Hermes Honcho 设计，零外部依赖、纯确定性）。

将注入 System Prompt 的记忆分为两层并独立控制刷新频率与预算：
1. 基础层（Base Layer）：`AUDIT MEMORY` / `USER PROFILE` 冻结快照。
   - `context_cadence == 0`（默认）：会话内永久冻结，最大限度命中 LLM Prefix Cache；
   - `context_cadence > 0`：每 N 轮允许刷新一次。
2. 会话补充层（Supplement Layer）：当前会话摘要/焦点（严格限长 `supplement_char_limit`，默认 600 字符）。
   - 按 `supplement_cadence`（默认每 2 轮）刷新一次，避免每轮重复计算或撑爆上下文。
3. `recall_mode == "tools"` 时跳过自动注入，仅由显式工具按需检索。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Callable, Dict, Literal, Optional, Tuple

RecallMode = Literal["hybrid", "context", "tools"]

DEFAULT_SUPPLEMENT_CHAR_LIMIT = 600
_MAX_SESSION_STATES = 500


@dataclass(frozen=True)
class LayeredContextConfig:
    """双层上下文正交节流与预算配置。"""

    recall_mode: RecallMode = "context"
    context_cadence: int = 0
    supplement_cadence: int = 2
    supplement_char_limit: int = DEFAULT_SUPPLEMENT_CHAR_LIMIT
    context_max_chars: Optional[int] = None

    def __post_init__(self) -> None:
        if self.recall_mode not in ("hybrid", "context", "tools"):
            raise ValueError(f"Invalid recall_mode: {self.recall_mode!r}")
        if self.context_cadence < 0:
            raise ValueError("context_cadence must be >= 0 (0 means frozen per session)")
        if self.supplement_cadence < 1:
            raise ValueError("supplement_cadence must be >= 1")
        if self.supplement_char_limit < 0:
            raise ValueError("supplement_char_limit must be >= 0")
        if self.context_max_chars is not None and self.context_max_chars < 0:
            raise ValueError("context_max_chars must be >= 0 or None")

    @property
    def should_expose_memory_tools(self) -> bool:
        """与 recallMode 矩阵对齐：hybrid/tools 暴露工具，context 隐藏工具。"""
        return self.recall_mode in ("hybrid", "tools")


@dataclass
class _SessionLayeredState:
    base_block: str = ""
    base_initialized: bool = False
    last_base_turn: int = 0
    supplement_block: str = ""
    supplement_initialized: bool = False
    last_supplement_turn: int = 0


def _truncate_block(text: str, limit: int) -> str:
    cleaned = (text or "").strip()
    if not cleaned or limit <= 0:
        return ""
    if len(cleaned) <= limit:
        return cleaned
    return cleaned[: max(limit - 1, 0)].rstrip() + "…"


class LayeredContextAssembler:
    """按轮次节流组装「基础画像 + 会话补充」双层记忆上下文。"""

    def __init__(self, config: Optional[LayeredContextConfig] = None) -> None:
        self.config = config or LayeredContextConfig()
        self._states: Dict[str, _SessionLayeredState] = {}

    def _get_state(self, session_id: str) -> _SessionLayeredState:
        key = str(session_id or "")
        state = self._states.get(key)
        if state is None:
            if len(self._states) >= _MAX_SESSION_STATES:
                oldest = next(iter(self._states))
                self._states.pop(oldest, None)
            state = _SessionLayeredState()
            self._states[key] = state
        return state

    def _should_refresh_base(self, state: _SessionLayeredState, turn_index: int) -> bool:
        if not state.base_initialized:
            return True
        if self.config.context_cadence == 0:
            return False
        return (turn_index - state.last_base_turn) >= self.config.context_cadence

    def _should_refresh_supplement(self, state: _SessionLayeredState, turn_index: int) -> bool:
        if not state.supplement_initialized:
            return True
        return (turn_index - state.last_supplement_turn) >= self.config.supplement_cadence

    def assemble(
        self,
        *,
        session_id: str,
        turn_index: int,
        base_provider: Callable[[bool], str],
        supplement_provider: Optional[Callable[[], str]] = None,
    ) -> Tuple[str, Dict[str, bool]]:
        """组装双层上下文，并返回 `(merged_text, refresh_flags)`。

        `base_provider(is_warm)` 会收到当前是否已存在基础上下文的布尔标记，
        便于上层在冷/热启动之间切换查询策略（借鉴 Honcho Cold/Warm Prompt）。
        """
        if self.config.recall_mode == "tools":
            return "", {"base_refreshed": False, "supplement_refreshed": False}

        turn = max(int(turn_index), 1)
        state = self._get_state(session_id)
        base_refreshed = False
        supplement_refreshed = False

        if self._should_refresh_base(state, turn):
            is_warm = state.base_initialized and bool(state.base_block)
            state.base_block = str(base_provider(is_warm) or "").strip()
            state.base_initialized = True
            state.last_base_turn = turn
            base_refreshed = True

        if supplement_provider is not None and self.config.supplement_char_limit > 0:
            if self._should_refresh_supplement(state, turn):
                raw_supp = str(supplement_provider() or "")
                state.supplement_block = _truncate_block(raw_supp, self.config.supplement_char_limit)
                state.supplement_initialized = True
                state.last_supplement_turn = turn
                supplement_refreshed = True

        parts = [p for p in (state.base_block, state.supplement_block) if p]
        merged = "\n\n".join(parts)
        if self.config.context_max_chars is not None:
            merged = _truncate_block(merged, self.config.context_max_chars)
        return merged, {
            "base_refreshed": base_refreshed,
            "supplement_refreshed": supplement_refreshed,
        }

    def invalidate(self, session_id: str) -> bool:
        """显式清空指定会话的双层缓存状态。"""
        return self._states.pop(str(session_id or ""), None) is not None
