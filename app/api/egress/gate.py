"""
app/api/egress/gate.py
======================
[出口门禁 / Matt Pocock Deep Module] 出站内容唯一出口

核心职责：
1. 按 EGRESS_POLICY 决定一条 OutboundItem 是否放行（唯一放行点）
2. 交付正文 (ANSWER) 整文门禁，并记录已交付正文供历史持久化
3. 强类型 SSE / 带内暗号 / 法律 JSON 三种传输形态的渲染（唯一渲染点）

输出不变式: 协调器只做「来源 → 级别」定级并产出 OutboundItem；是否可见、如何编码
一律在此决定。级别与事件类型不匹配的条目按缺陷处理并直接拦截（默认拒绝）。
历史持久化只能取 delivered_answer：它只累计 ANSWER 级别，管理员专属内容永不落盘。
"""

from __future__ import annotations

import json
from collections import Counter
from typing import Any, Dict, Iterable, Iterator, List, Optional, Tuple

from loguru import logger

from app.api.egress.contracts import Audience, ContentClass, OutboundItem, Transport
from app.api.egress.normalize import normalize_content
from app.api.egress.policy import (
    EVENT_ALLOWED_CLASSES,
    EGRESS_POLICY,
    AnswerProfile,
    answer_profile_for,
)
from app.api.events.sse_contract import SSEEvent, SSEEventType
from app.skills.security.protocol_filter import sanitize_answer_text

_Resolved = Tuple[ContentClass, Optional[SSEEventType], Any, Optional[str]]
INVALID = "invalid"
_THOUGHT_CLASSES = (ContentClass.REASONING, ContentClass.NODE_INTERMEDIATE)


def filter_answer_text(text: Any, *, domain: Optional[str] = None) -> str:
    """交付正文整文门禁（无状态）：非流式 JSON 出口的文本字段与流式出口共用同一策略档位。"""
    profile: AnswerProfile = answer_profile_for(domain)
    raw = text if isinstance(text, str) else str(text or "")
    return sanitize_answer_text(
        raw,
        leak_patterns=profile.leak_patterns,
        mask_identifiers=profile.mask_identifiers,
        mask_sql_keywords=profile.mask_sql_keywords,
        drop_tech_meta_sentences=profile.drop_tech_meta_sentences,
    )


_HISTORY_TURN_TYPES = ("human", "ai", "assistant")


def history_messages_for_client(messages: Iterable[Any], *, domain: Optional[str] = None) -> List[Dict[str, str]]:
    """历史接口出口：只公开用户与 AI 轮次。

    AI 正文读取时再过一次整文门禁：新落盘的正文已是门禁放行后的文本（过滤幂等），
    修复前落盘的存量记录则在此兜底，避免历史接口成为旁路。用户自己的消息保持原样。
    """
    exposed: List[Dict[str, str]] = []
    for msg in messages:
        turn_type = getattr(msg, "type", None)
        if turn_type not in _HISTORY_TURN_TYPES:
            continue
        content = getattr(msg, "content", "")
        text = content if isinstance(content, str) else normalize_content(content)
        exposed.append({
            "role": "user" if turn_type == "human" else "ai",
            "content": text if turn_type == "human" else filter_answer_text(text, domain=domain),
        })
    return exposed


class EgressGate:
    """每请求一个实例，生命周期与一次响应一致。"""

    def __init__(
        self,
        *,
        audience: Audience,
        transport: Transport,
        domain: Optional[str] = None,
    ):
        self.audience = audience
        self.transport = transport
        self._domain = domain
        self._allowed = EGRESS_POLICY[audience]
        self._profile: AnswerProfile = answer_profile_for(domain)
        self._delivered_answer = ""
        self._in_thought = False
        self.dropped: Counter[str] = Counter()  # 被拦下的内容级别计数（可观测）

    @property
    def is_admin(self) -> bool:
        return self.audience is Audience.ADMIN

    @property
    def delivered_answer(self) -> str:
        """已通过门禁的交付正文累计（历史持久化与回填的唯一数据源）。"""
        return self._delivered_answer

    # ── 对外接缝 ──────────────────────────────────────────────
    def render(self, item: OutboundItem) -> Iterator[str]:
        """放行判定 + 渲染。被拦截的条目不产生任何输出。"""
        for resolved in self._resolve(item):
            yield from self._emit(resolved)

    def close(self) -> Iterator[str]:
        """流结束时收尾：闭合尚未关闭的带内容器。"""
        yield from self._close_thought()

    def pass_answer(self, text: Any) -> str:
        """交付正文整文门禁：只接受完整文本，严禁传入流式片段。"""
        cleaned = filter_answer_text(text, domain=self._domain)
        if cleaned:
            self._delivered_answer += cleaned
        return cleaned

    # ── 放行判定 ──────────────────────────────────────────────
    def _resolve(self, item: OutboundItem) -> Iterator[_Resolved]:
        validated = self._validated(item)
        if validated is None:
            return
        cls, event, data, _ = validated
        if cls in self._allowed:
            yield validated
            return
        self.dropped[cls.value] += 1
        alt = item.user_alt
        if alt is None or cls is not ContentClass.DIAGNOSTIC:
            return
        # DIAGNOSTIC 的普通用户替代载荷：由生产方显式声明，门禁只负责放行
        if isinstance(alt, dict):
            yield (cls, event, alt, None)
        elif event is SSEEventType.ERROR:
            payload: Dict[str, Any] = {"error": str(alt)}
            if isinstance(data, dict) and data.get("run_id"):
                payload["run_id"] = data["run_id"]
            yield (cls, event, payload, None)
        else:
            yield (ContentClass.ANSWER, SSEEventType.MESSAGE, str(alt), str(alt))

    def _validated(self, item: OutboundItem) -> Optional[_Resolved]:
        event = item.event
        if event is None:
            # 法律 JSON 传输按载荷渲染，无需 SSE 事件或带内帧；其余形态必须至少有一种可渲染
            if item.legacy is None and self.transport is not Transport.LEGAL_JSON:
                self.dropped[INVALID] += 1
                return None
            return (item.cls, None, item.data, item.legacy)
        allowed = EVENT_ALLOWED_CLASSES.get(event)
        if allowed is None or item.cls not in allowed:
            self.dropped[INVALID] += 1
            logger.error(
                f"🚫 [EgressGate] 条目级别与事件类型不匹配，已拦截: cls={item.cls.value} event={event.value}"
            )
            return None
        return (item.cls, event, item.data, item.legacy)

    # ── 渲染 ──────────────────────────────────────────────────
    def _emit(self, resolved: _Resolved) -> Iterator[str]:
        cls, event, data, legacy = resolved
        if self.transport is Transport.LEGAL_JSON:
            frame = self._legal_json_frame(cls, data)
            if frame:
                yield frame
            return
        if self.transport is Transport.TYPED_SSE:
            if event is None:
                return
            if cls is ContentClass.ANSWER:
                text = self.pass_answer(data)
                if not text:
                    return
                data = text
            elif cls is ContentClass.TITLE:
                data = self._pass_title(data)
                if not data:
                    return
            yield SSEEvent(event=event, data=data).to_sse_packet()
            return
        yield from self._emit_legacy(resolved)

    def _emit_legacy(self, resolved: _Resolved) -> Iterator[str]:
        cls, event, data, legacy = resolved
        if cls in _THOUGHT_CLASSES:
            node = data.get("node", "") if isinstance(data, dict) else ""
            text = data.get("text") if isinstance(data, dict) else str(data or "")
            if not text:
                return
            if not self._in_thought:
                self._in_thought = True
                yield f"\n:::thought\n**【{node}】**\n"
            yield text
            return
        yield from self._close_thought()
        if cls is ContentClass.ANSWER:
            text = self.pass_answer(data)
            if text:
                yield text
        elif cls is ContentClass.PROGRESS:
            if legacy is not None:
                yield legacy
            elif event is SSEEventType.STATUS:
                yield from self._legacy_status_frames(data)
        elif legacy is not None:
            yield legacy

    def _close_thought(self) -> Iterator[str]:
        if self._in_thought:
            self._in_thought = False
            yield "\n:::\n\n"

    @staticmethod
    def _legacy_status_frames(data: Any) -> Iterator[str]:
        if isinstance(data, dict):
            message = data.get("message") or data.get("display_name") or data.get("warning")
            if message:
                yield f"[[[STATUS: {message}]]]\n\n"
        elif isinstance(data, str) and data:
            yield data

    def _legal_json_frame(self, cls: ContentClass, data: Any) -> Optional[str]:
        if cls is ContentClass.CONTROL:
            return "data: [DONE]\n\n"
        cleaned = self._clean_payload(data)
        return f"data: {json.dumps(cleaned, ensure_ascii=False)}\n\n" if cleaned is not None else None

    def _clean_payload(self, value: Any) -> Any:
        """法律 JSON 载荷：字符串字段按交付域档位过滤（法律档位仅剥离协议标签）。"""
        profile = self._profile
        if isinstance(value, str):
            return sanitize_answer_text(
                value,
                leak_patterns=profile.leak_patterns,
                mask_identifiers=profile.mask_identifiers,
                mask_sql_keywords=profile.mask_sql_keywords,
            )
        if isinstance(value, dict):
            return {key: self._clean_payload(val) for key, val in value.items()}
        if isinstance(value, list):
            return [self._clean_payload(val) for val in value]
        return value

    def _pass_title(self, data: Any) -> Any:
        profile = self._profile
        mask = dict(
            leak_patterns=profile.leak_patterns,
            mask_identifiers=profile.mask_identifiers,
            mask_sql_keywords=profile.mask_sql_keywords,
        )
        if isinstance(data, dict):
            title = sanitize_answer_text(str(data.get("title") or ""), **mask)
            return {**data, "title": title} if title else None
        title = sanitize_answer_text(str(data or ""), **mask)
        return title or None
