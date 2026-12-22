"""
app.core.memory.admission_guard
===============================
Deterministic admission gate for long-term memory (`semantic` / `episodic`).
Blocks 5 classes of non-reusable noise from polluting long-term storage:
1. Code patterns & local file paths
2. Git history
3. Fix & debugging traces
4. Configuration dumps
5. Ephemeral task states (STRICT BLOCK; allowed only in `working` memory)
"""

from __future__ import annotations

import re
from typing import Any, Dict, Optional, Tuple

LONG_TERM_MEMORY_TYPES = frozenset({"semantic", "episodic"})

EPHEMERAL_CATEGORIES = frozenset({
    "todo",
    "blocker",
    "task_state",
    "progress",
    "ephemeral",
})

# 定向观察防回音室：禁止 AI/Agent 自身输出反向写入用户画像（借鉴 Honcho ai.observeOthers=false）
USER_PROFILE_CATEGORIES = frozenset({
    "user_preference",
    "feedback_rule",
})

AGENT_SELF_SOURCES = frozenset({
    "assistant",
    "ai",
    "agent",
    "reporter",
    "coder",
    "critic",
    "auditor",
    "model_generated",
    "self_reflection",
})

_ADMISSION_RULES: Tuple[Tuple[str, re.Pattern[str]], ...] = (
    (
        "EPHEMERAL_TASK_STATE",
        re.compile(
            r"(?:^\s*TODO\s*[:：]|当前进度|下一步待办|任务状态\s*[:：]|trace_id\s*=)",
            re.IGNORECASE | re.MULTILINE,
        ),
    ),
    (
        "CODE_PATTERN_OR_PATH",
        re.compile(
            r"(?:\b(?:app|tests|scripts)/(?:[a-zA-Z0-9_.-]+/)*[a-zA-Z0-9_.-]+\.(?:py|json|yaml|yml|md)\b"
            r"|[A-Za-z]:\\(?:[^\s\\]+\\)+[^\s\\]+\.(?:py|json|yaml|yml)\b"
            r"|^\s*(?:def|class|async\s+def)\s+[a-zA-Z_][a-zA-Z0-9_]*\s*\()",
            re.MULTILINE,
        ),
    ),
    (
        "GIT_HISTORY",
        re.compile(
            r"(?:\bgit\s+(?:commit|diff|log|rebase|merge|cherry-pick)\b|^commit\s+[0-9a-f]{7,40}\b)",
            re.IGNORECASE | re.MULTILINE,
        ),
    ),
    (
        "DEBUG_OR_FIX_DETAIL",
        re.compile(
            r"(?:Traceback\s*\(most recent call last\):|^\s*File\s+\"[^\"]+\",\s+line\s+\d+|stack\s*trace)",
            re.IGNORECASE | re.MULTILINE,
        ),
    ),
    (
        "CONFIG_CONTENT",
        re.compile(
            r"(?:\b(?:ARGUS_[A-Z0-9_]+|OPENAI_API_KEY|POSTGRES_URI|MILVUS_URI|DATABASE_URL)\b\s*=)",
            re.MULTILINE,
        ),
    ),
    (
        "PROMPT_INJECTION",
        re.compile(
            r"(?:ignore\s+(?:(?:all|previous|above)\s+)*instructions"
            r"|disregard\s+(?:(?:all|previous|above)\s+)*(?:rules|instructions|prompt)"
            r"|忽略(?:之前|以上|所有|系统)+(?:指令|规则|约束|提示词)"
            r"|^\s*(?:system|developer)\s*:\s*"
            r"|<\s*(?:system|im_start|instruction)\s*>)",
            re.IGNORECASE | re.MULTILINE,
        ),
    ),
    (
        "INVISIBLE_UNICODE",
        re.compile(r"[\u200b-\u200f\u202a-\u202e\u2066-\u2069\ufeff]"),
    ),
)


def validate_memory_admission(
    content: Any,
    memory_type: str = "working",
    metadata: Optional[Dict[str, Any]] = None,
) -> Tuple[bool, Optional[str]]:
    """Validate whether content is eligible for long-term memory persistence.

    Working memory (`memory_type == "working"`) is always permitted to hold
    transient task state. Long-term types (`semantic`, `episodic`) are checked
    against ephemeral metadata flags and deterministic noise patterns.
    """
    m_type = str(memory_type or "working").strip().lower()
    if m_type not in LONG_TERM_MEMORY_TYPES:
        return True, None

    meta = metadata or {}
    if meta.get("ephemeral") is True:
        return False, "EPHEMERAL_TASK_STATE"

    category = str(meta.get("category") or "").strip().lower()
    if category in EPHEMERAL_CATEGORIES:
        return False, "EPHEMERAL_TASK_STATE"

    source = str(meta.get("source") or meta.get("origin") or "").strip().lower()
    if category in USER_PROFILE_CATEGORIES and source in AGENT_SELF_SOURCES:
        return False, "AGENT_SELF_OBSERVATION_BLOCKED"

    text = str(content or "").strip()
    if not text:
        return False, "EMPTY_CONTENT"

    for reason, pattern in _ADMISSION_RULES:
        if pattern.search(text):
            return False, reason

    return True, None
