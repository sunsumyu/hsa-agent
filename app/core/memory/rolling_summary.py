"""
app/core/memory/rolling_summary.py
==================================
Incremental rolling summary compactor and JSON-serializable WorkingMemorySlots
preserving deterministic verified metrics and confirmed exclusions across trimming.
"""

from __future__ import annotations

import asyncio
import re
from typing import Any, Awaitable, Callable, Dict, List, Literal, Optional, Sequence, Tuple
from xml.sax.saxutils import escape

from loguru import logger
from pydantic import BaseModel, Field

from app.core.memory.message_sanitizer import count_message_tokens_estimate, partition_overflow
from app.core.memory.pii_scrubber import pii_scrubber
from app.core.protocol.structured_output_guard import strip_thought_blocks

_TIME_RANGE_RE = re.compile(
    r"(\d{4}\s*年(?:\s*\d{1,2}\s*月(?:\s*\d{1,2}\s*日)?)?(?:\s*[至到\-~]\s*(?:\d{4}\s*年)?\s*\d{1,2}\s*月(?:\s*\d{1,2}\s*日)?)?"
    r"|\d{4}[-/]\d{1,2}(?:[-/]\d{1,2})?(?:\s*[至到\-~]\s*\d{4}[-/]\d{1,2}(?:[-/]\d{1,2})?)?"
    r"|(?:本月|上月|今年|去年|近[一二三六两1-9][个]?月|近一年))"
)
_EXCLUSION_RE = re.compile(r"(?:排除|剔除|不含|除去)([^，。；;！!\n]{2,28})")


def _mask_and_dedupe(items: Sequence[str], *, limit: int) -> List[str]:
    seen = set()
    cleaned: List[str] = []
    for raw in items:
        masked = pii_scrubber.mask_sensitive_data(str(raw or "")).strip()
        if not masked or masked in seen:
            continue
        seen.add(masked)
        cleaned.append(masked[:80])
        if len(cleaned) >= limit:
            break
    return cleaned


class VerifiedMetricSnapshot(BaseModel):
    """Deterministic audit reconciliation metric snapshot injected across turns."""

    label: str
    record_count: int = Field(ge=0)
    total_amount: float = 0.0
    source: Literal["deterministic_reconciliation"] = "deterministic_reconciliation"


class WorkingMemorySlots(BaseModel):
    """JSON-serializable working memory slots exempt from sliding-window eviction."""

    active_domain: Literal["audit", "legal"] = "audit"
    time_range: Optional[str] = None
    target_entities: List[str] = Field(default_factory=list)
    confirmed_exclusions: List[str] = Field(default_factory=list)
    verified_metrics: List[VerifiedMetricSnapshot] = Field(default_factory=list)
    open_questions: List[str] = Field(default_factory=list)

    def merge_deterministic(
        self,
        *,
        active_domain: Optional[Literal["audit", "legal"]] = None,
        time_range: Optional[str] = None,
        target_entities: Optional[Sequence[str]] = None,
        confirmed_exclusions: Optional[Sequence[str]] = None,
        verified_metrics: Optional[Sequence[VerifiedMetricSnapshot]] = None,
        open_questions: Optional[Sequence[str]] = None,
    ) -> "WorkingMemorySlots":
        """Deterministically merge updates with deduplication, caps, and PII masking."""
        eff_time = pii_scrubber.mask_sensitive_data(time_range or self.time_range or "").strip() or None
        merged_entities = _mask_and_dedupe([*self.target_entities, *(target_entities or ())], limit=12)
        merged_exclusions = _mask_and_dedupe([*self.confirmed_exclusions, *(confirmed_exclusions or ())], limit=10)
        merged_questions = _mask_and_dedupe([*self.open_questions, *(open_questions or ())], limit=6)

        metric_map: Dict[str, VerifiedMetricSnapshot] = {m.label: m for m in self.verified_metrics}
        for m in verified_metrics or ():
            safe_label = pii_scrubber.mask_sensitive_data(m.label).strip()[:60]
            if safe_label:
                metric_map[safe_label] = m.model_copy(update={"label": safe_label})

        return WorkingMemorySlots(
            active_domain=active_domain or self.active_domain,
            time_range=eff_time[:60] if eff_time else None,
            target_entities=merged_entities,
            confirmed_exclusions=merged_exclusions,
            verified_metrics=list(metric_map.values())[:8],
            open_questions=merged_questions,
        )

    def render_xml(self, rolling_summary: str = "") -> str:
        """Render non-empty working memory slots and rolling summary into XML context."""
        safe_summary = pii_scrubber.mask_sensitive_data(rolling_summary or "").strip()
        has_slots = any(
            [
                self.time_range,
                self.target_entities,
                self.confirmed_exclusions,
                self.verified_metrics,
                self.open_questions,
            ]
        )
        if not has_slots and not safe_summary:
            return ""
        lines = ["<working_memory_context>", f"  <active_domain>{escape(self.active_domain)}</active_domain>"]
        if self.time_range:
            lines.append(f"  <time_range>{escape(self.time_range)}</time_range>")
        if self.target_entities:
            lines.append(f"  <target_entities>{escape(', '.join(self.target_entities))}</target_entities>")
        if self.confirmed_exclusions:
            lines.append(f"  <confirmed_exclusions>{escape('; '.join(self.confirmed_exclusions))}</confirmed_exclusions>")
        if self.verified_metrics:
            metric_txt = "; ".join(
                f"{m.label}: {m.record_count}笔 / ¥{m.total_amount:,.2f} [{m.source}]"
                for m in self.verified_metrics
            )
            lines.append(f"  <verified_metrics>{escape(metric_txt)}</verified_metrics>")
        if self.open_questions:
            lines.append(f"  <open_questions>{escape('; '.join(self.open_questions))}</open_questions>")
        if safe_summary:
            lines.append(f"  <rolling_summary>{escape(safe_summary)}</rolling_summary>")
        lines.append("</working_memory_context>")
        return "\n".join(lines)


class CompactionOutcome(BaseModel):
    """Structured summary of one sliding-window compaction check."""

    kept_messages_count: int
    evicted_messages_count: int
    rolling_summary: str = ""
    working_slots: WorkingMemorySlots = Field(default_factory=WorkingMemorySlots)
    mode: Literal["noop", "llm", "heuristic_fallback"] = "noop"


def _msg_role_text(msg: Any) -> Tuple[str, str]:
    if isinstance(msg, dict):
        return str(msg.get("role") or msg.get("type") or "").lower(), str(msg.get("content") or "")
    return str(getattr(msg, "type", msg.__class__.__name__) or "").lower(), str(getattr(msg, "content", "") or "")


def extract_slots_heuristically(
    messages: Sequence[Any],
    existing: Optional[WorkingMemorySlots] = None,
) -> WorkingMemorySlots:
    """Extract time range and exclusion rules from human messages without inventing metrics."""
    base = existing or WorkingMemorySlots()
    detected_time: Optional[str] = None
    exclusions: List[str] = []
    for msg in messages:
        role, content = _msg_role_text(msg)
        if role not in ("human", "user"):
            continue
        t_match = _TIME_RANGE_RE.search(content)
        if t_match:
            detected_time = t_match.group(1).strip()
        for ex in _EXCLUSION_RE.findall(content):
            exclusions.append(ex.strip())
    return base.merge_deterministic(time_range=detected_time, confirmed_exclusions=exclusions)


def build_heuristic_rolling_summary(
    evicted_messages: Sequence[Any],
    previous_summary: str = "",
    max_chars: int = 400,
) -> str:
    """Build deterministic PII-masked rolling summary from evicted messages."""
    snippets: List[str] = []
    prev_clean = pii_scrubber.mask_sensitive_data(previous_summary or "").strip()
    if prev_clean:
        snippets.append(f"[前序摘要] {prev_clean}")

    for msg in evicted_messages:
        role, content = _msg_role_text(msg)
        if role not in ("human", "user", "ai", "assistant"):
            continue
        tag = "用户" if role in ("human", "user") else "助手"
        safe_txt = pii_scrubber.mask_sensitive_data(content).replace("\n", " ").strip()
        if safe_txt:
            snippets.append(f"{tag}: {safe_txt[:90]}")

    combined = " | ".join(snippets)
    return combined[:max_chars] if len(combined) > max_chars else combined


class RollingContextCompactor:
    """Incremental context compactor combining sliding-window eviction with working slots."""

    def __init__(
        self,
        llm_caller: Optional[Callable[[str], Awaitable[Any]]] = None,
        *,
        max_summary_chars: int = 400,
    ):
        self._llm_caller = llm_caller
        self._max_summary_chars = max(80, int(max_summary_chars))

    def _build_compaction_prompt(self, evicted: Sequence[Any], previous_summary: str) -> str:
        evicted_lines = []
        for msg in evicted:
            role, content = _msg_role_text(msg)
            safe_txt = pii_scrubber.mask_sensitive_data(content).replace("\n", " ").strip()[:160]
            if safe_txt:
                evicted_lines.append(f"- {role}: {safe_txt}")
        prev_txt = pii_scrubber.mask_sensitive_data(previous_summary or "").strip() or "无"
        joined = "\n".join(evicted_lines) or "- 无新增实质轮次"
        return (
            f"请将以下【前序滚动摘要】与【即将淘汰的旧对话】压缩合并为不超过 {self._max_summary_chars} 字的中文连续摘要：\n"
            f"要求：保留已确认的时间范围、排查对象、排除条件与核心结论；禁止泄露隐私与输出英文草稿。\n"
            f"【前序滚动摘要】：{prev_txt}\n"
            f"【即将淘汰的旧对话】：\n{joined}"
        )

    async def compact_if_needed(
        self,
        messages: Sequence[Any],
        *,
        previous_summary: str = "",
        existing_slots: Optional[WorkingMemorySlots] = None,
        max_total: int = 12,
        keep_head: int = 2,
        keep_tail: int = 6,
        max_tokens: Optional[int] = None,
        timeout_seconds: float = 5.0,
    ) -> Tuple[List[Any], CompactionOutcome]:
        """Partition overflowing messages and incrementally fold evicted turns into a rolling summary."""
        msg_list = list(messages)
        kept, evicted = partition_overflow(msg_list, max_total=max_total, keep_head=keep_head, keep_tail=keep_tail)
        if not evicted and max_tokens is not None and len(msg_list) > (keep_head + keep_tail):
            if count_message_tokens_estimate(msg_list) > max_tokens:
                kept, evicted = partition_overflow(
                    msg_list,
                    max_total=keep_head + keep_tail,
                    keep_head=keep_head,
                    keep_tail=keep_tail,
                )

        slots = extract_slots_heuristically(msg_list, existing=existing_slots)
        safe_prev = pii_scrubber.mask_sensitive_data(previous_summary or "").strip()[: self._max_summary_chars]
        if not evicted:
            return kept, CompactionOutcome(
                kept_messages_count=len(kept),
                evicted_messages_count=0,
                rolling_summary=safe_prev,
                working_slots=slots,
                mode="noop",
            )

        if self._llm_caller is not None:
            prompt = self._build_compaction_prompt(evicted, safe_prev)
            try:
                raw_resp = await asyncio.wait_for(self._llm_caller(prompt), timeout=timeout_seconds)
                cleaned = strip_thought_blocks(str(getattr(raw_resp, "content", raw_resp) or ""))
                safe_summary = pii_scrubber.mask_sensitive_data(cleaned).strip()[: self._max_summary_chars]
                if safe_summary:
                    return kept, CompactionOutcome(
                        kept_messages_count=len(kept),
                        evicted_messages_count=len(evicted),
                        rolling_summary=safe_summary,
                        working_slots=slots,
                        mode="llm",
                    )
            except Exception as exc:
                logger.warning(f"[RollingContextCompactor] LLM 滚动摘要异常，回退启发式摘要: {exc}")

        fallback_summary = build_heuristic_rolling_summary(
            evicted,
            previous_summary=safe_prev,
            max_chars=self._max_summary_chars,
        )
        return kept, CompactionOutcome(
            kept_messages_count=len(kept),
            evicted_messages_count=len(evicted),
            rolling_summary=fallback_summary,
            working_slots=slots,
            mode="heuristic_fallback",
        )
