"""
app.core.tool_engine.loop_detector
==================================
Domain-agnostic action fingerprint loop & oscillation detector.
Detects repeated identical tool calls (A -> A -> A) and 2-step oscillations
(A -> B -> A -> B) within an execution scope before exhausting step budgets.
"""

from __future__ import annotations

import hashlib
import json
from collections import deque
from contextlib import contextmanager
from contextvars import ContextVar
from typing import Any, Deque, Dict, Iterator, Optional, Tuple


def compute_action_fingerprint(tool_name: str, arguments: Any) -> Tuple[str, str]:
    """Compute a deterministic (tool_name, args_hash) fingerprint."""
    try:
        serialized = json.dumps(arguments or {}, sort_keys=True, ensure_ascii=False, default=str)
    except Exception:
        serialized = str(arguments or "")
    args_hash = hashlib.sha256(serialized.encode("utf-8")).hexdigest()[:16]
    return str(tool_name or ""), args_hash


class ActionLoopDetector:
    """Tracks recent action fingerprints to catch infinite loops and oscillations."""

    def __init__(self, window_size: int = 8, repeat_threshold: int = 3):
        self.window_size = max(4, int(window_size))
        self.repeat_threshold = max(2, int(repeat_threshold))
        self._history: Deque[Tuple[str, str]] = deque(maxlen=self.window_size)

    def record_and_check(self, tool_name: str, arguments: Any) -> Optional[str]:
        """Record an action and return a loop reason if a loop/oscillation is detected."""
        fp = compute_action_fingerprint(tool_name, arguments)
        self._history.append(fp)

        # 1. Exact repeat check (e.g. A -> A -> A)
        if sum(1 for item in self._history if item == fp) >= self.repeat_threshold:
            return f"EXACT_REPEAT:{fp[0]}"

        # 2. 2-step oscillation check (A -> B -> A -> B)
        if len(self._history) >= 4:
            a1, b1, a2, b2 = (
                self._history[-4],
                self._history[-3],
                self._history[-2],
                self._history[-1],
            )
            if a1 == a2 and b1 == b2 and a1 != b1:
                return f"OSCILLATION_LOOP:{a1[0]}<->{b1[0]}"

        return None


_ACTIVE_LOOP_DETECTOR: ContextVar[Optional[ActionLoopDetector]] = ContextVar(
    "_ACTIVE_LOOP_DETECTOR", default=None
)


@contextmanager
def action_loop_scope(
    window_size: int = 8,
    repeat_threshold: int = 3,
) -> Iterator[ActionLoopDetector]:
    """Activate a per-run ActionLoopDetector for the current async/sync scope."""
    detector = ActionLoopDetector(window_size=window_size, repeat_threshold=repeat_threshold)
    token = _ACTIVE_LOOP_DETECTOR.set(detector)
    try:
        yield detector
    finally:
        _ACTIVE_LOOP_DETECTOR.reset(token)


def check_active_action_loop(tool_name: str, arguments: Any) -> Optional[str]:
    """Check the active loop detector if one is bound to the current execution scope."""
    detector = _ACTIVE_LOOP_DETECTOR.get()
    if detector is None:
        return None
    return detector.record_and_check(tool_name, arguments)
