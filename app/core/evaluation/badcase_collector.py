"""
app.core.evaluation.badcase_collector
=====================================
Lightweight thread-safe Badcase collector for closing the semi-automated
evaluation flywheel without heavy training pipelines.

Captures high-signal failure/friction events into JSONL (`data/badcases.jsonl`):
- `REPEATED_QUESTION`: user asks the same normalized intent consecutively
- `ESCAPE_HATCH_TRIGGERED`: reflection retries exhausted
- `ZERO_ROW_ENTITY_MISS`: entity-filtered query returned 0 rows
- `USER_THUMBS_DOWN`: explicit negative user feedback
"""

from __future__ import annotations

import json
import os
import threading
from datetime import datetime, timezone
from typing import Any, Dict, Optional

from loguru import logger

from app.core.memory.action_cache import ActionCacheManager
from app.core.memory.pii_scrubber import pii_scrubber

DEFAULT_BADCASE_PATH = "data/badcases.jsonl"

VALID_BADCASE_SIGNALS = frozenset({
    "REPEATED_QUESTION",
    "ESCAPE_HATCH_TRIGGERED",
    "ZERO_ROW_ENTITY_MISS",
    "USER_THUMBS_DOWN",
})


class BadcaseCollector:
    """Thread-safe JSONL badcase collector with PII scrubbing."""

    def __init__(self, file_path: str = DEFAULT_BADCASE_PATH):
        self.file_path = file_path
        self._lock = threading.RLock()

    def record(
        self,
        signal_type: str,
        question: str,
        *,
        session_id: str = "",
        trace_id: str = "",
        sql: str = "",
        detail: str = "",
        metadata: Optional[Dict[str, Any]] = None,
    ) -> bool:
        """Append a scrubbed badcase entry to JSONL."""
        sig = str(signal_type or "").strip().upper()
        if sig not in VALID_BADCASE_SIGNALS:
            raise ValueError(f"Unsupported badcase signal: {signal_type}")

        safe_q = pii_scrubber.mask_sensitive_data(str(question or "").strip())
        if not safe_q:
            return False

        entry = {
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "signal_type": sig,
            "question": safe_q,
            "normalized_question": ActionCacheManager.normalize_question(safe_q),
            "session_id": str(session_id or ""),
            "trace_id": str(trace_id or ""),
            "sql": str(sql or ""),
            "detail": pii_scrubber.mask_sensitive_data(str(detail or "")),
            "metadata": metadata or {},
        }

        with self._lock:
            try:
                dir_name = os.path.dirname(self.file_path)
                if dir_name:
                    os.makedirs(dir_name, exist_ok=True)
                with open(self.file_path, "a", encoding="utf-8") as f:
                    f.write(json.dumps(entry, ensure_ascii=False) + "\n")
                return True
            except Exception as exc:
                logger.warning(f"[BadcaseCollector] Failed to record badcase: {exc}")
                return False

    def check_and_record_repeated_question(
        self,
        current_question: str,
        previous_question: str,
        *,
        session_id: str = "",
        trace_id: str = "",
    ) -> bool:
        """Record REPEATED_QUESTION if two consecutive turns share the same normalized intent."""
        curr_norm = ActionCacheManager.normalize_question(current_question)
        prev_norm = ActionCacheManager.normalize_question(previous_question)
        if not curr_norm or curr_norm != prev_norm:
            return False
        return self.record(
            "REPEATED_QUESTION",
            current_question,
            session_id=session_id,
            trace_id=trace_id,
            detail="Consecutive turns normalized to identical intent",
        )


badcase_collector = BadcaseCollector()
