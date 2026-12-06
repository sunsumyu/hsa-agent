"""
app/api/legal_stream_items.py
=============================
[Legal Agent] 法律流出站条目装配器（纯函数）

把降级提示、人工补证卡片、算力遥测、推演中断等装配为带级别的 OutboundItem。
内容定级在此完成，放行与渲染由出口门禁 (app/api/egress) 执行：
- 面向用户的说明 → ANSWER / PROGRESS
- 降级原因、异常原文 → DIAGNOSTIC（仅管理员可见，永不进入历史）
- Token 用量 → TELEMETRY（仅管理员可见）
"""

from __future__ import annotations

from typing import Any, Dict, List, Optional

from app.api.egress import ContentClass, OutboundItem
from app.api.egress.legacy import engine_frame, resource_frame, status_frame, version_frame
from app.api.events.sse_contract import SSEEventType
from domains.legal.api.legal_section_formatters import _format_hitl_card


def _build_legal_title_and_done_items(session_id: str, meta: Optional[Dict[str, Any]]) -> List[OutboundItem]:
    """会话标题与结束信封（带内暗号格式下不渲染，由门禁按传输形态决定）。"""
    items: List[OutboundItem] = []
    if meta and meta.get("title"):
        items.append(OutboundItem.title(session_id, meta["title"], meta.get("title_source", "fallback")))
    items.append(OutboundItem.control())
    return items


def _legal_engine_header_items() -> List[OutboundItem]:
    """引擎与版本声明头（诊断信息，仅管理员可见）。"""
    return [
        OutboundItem(
            ContentClass.DIAGNOSTIC, SSEEventType.ENGINE, "Argus-Legal-Agent", engine_frame("Argus-Legal-Agent")
        ),
        OutboundItem(
            ContentClass.DIAGNOSTIC, SSEEventType.VERSION, "Argus-Legal-v2.0", version_frame("Argus-Legal-v2.0") + "\n\n"
        ),
    ]


def _legal_in_flight_items() -> List[OutboundItem]:
    """会话并发拦截提示。"""
    wait_msg = "⚠️ 当前会话已有法律辩法推演正在进行中，请等待上一轮完成后再发起新问题。"
    wait_status = "正在处理上一轮法律辩法推演，请勿重复提交..."
    return [
        OutboundItem.progress({"message": wait_status, "in_flight": True}, status_frame(wait_status)),
        OutboundItem.answer(wait_msg),
        OutboundItem.control(),
    ]


def _degraded_notice() -> str:
    """面向用户的降级提示：不含降级原因原文。"""
    return (
        "\n\n> [!NOTE]\n"
        "> **推理引擎提示**：当前模型算力池暂不可用或超时，"
        "本次报告已自动降级为确定性法律规则引擎生成。"
    )


def _degraded_reason_item(usage: Any) -> Optional[OutboundItem]:
    """降级原因原文属诊断信息：仅管理员可见，永不进入交付正文与历史。"""
    if not isinstance(usage, dict) or not usage.get("degraded"):
        return None
    reason = str(usage.get("degrade_reason") or "").strip()
    if not reason:
        return None
    detail = f"\n\n> [!NOTE]\n> **降级原因**: `{reason}`"
    return OutboundItem(ContentClass.DIAGNOSTIC, SSEEventType.MESSAGE, detail, detail)


def _telemetry_item(role_tag: str, prompt_tok: int, comp_tok: int, degraded: bool = False, legacy_prefix: str = "") -> OutboundItem:
    """算力遥测条目（仅管理员可见；带内暗号沿用既定格式）。"""
    return OutboundItem(
        ContentClass.TELEMETRY,
        SSEEventType.RESOURCE,
        {"role": role_tag, "cost": 0.0, "prompt": prompt_tok, "completion": comp_tok, "degraded": degraded},
        resource_frame(role_tag, prompt_tok, comp_tok, prefix=legacy_prefix),
    )


def _legal_failure_items(exc: BaseException) -> List[OutboundItem]:
    """推演中断：普通用户只收到通用提示；异常原文仅管理员可见，且永不落盘。"""
    notice = "\n\n> [!CAUTION]\n> **法律辩法推理中断**: 处理过程中出现异常，请稍后重试；如持续异常，请联系系统管理员。"
    detail = f"\n\n> [!CAUTION]\n> **法律辩法推理中断**: {exc}"
    user_summary = "法律辩法推理中断，请稍后重试；如持续异常，请联系系统管理员。"
    return [
        OutboundItem(ContentClass.DIAGNOSTIC, SSEEventType.MESSAGE, detail, detail, user_alt=notice),
        OutboundItem(
            ContentClass.DIAGNOSTIC,
            SSEEventType.ERROR,
            {"error": str(exc), "model_id": "Argus-Legal-Agent"},
            user_alt=user_summary,
        ),
    ]


def _finalize_dialectic_items(
    *,
    delivered_answer: str,
    token_usage: Dict[str, Any],
    hitl_values: Optional[Dict[str, Any]],
) -> List[OutboundItem]:
    """装配降级提示、人工补证卡片与算力遥测条目（持久化由调用方按门禁放行结果执行）。"""
    items: List[OutboundItem] = []
    if isinstance(token_usage, dict) and token_usage.get("degraded") and "推理引擎提示" not in delivered_answer:
        items.append(OutboundItem.answer(_degraded_notice()))
        reason_item = _degraded_reason_item(token_usage)
        if reason_item:
            items.append(reason_item)
    if hitl_values is not None:
        hitl_status = "⏸️ 等待人工补充缺失证据（或回复“跳过”继续）..."
        items.append(OutboundItem.progress({"message": hitl_status}, status_frame(hitl_status)))
        items.append(OutboundItem.answer(_format_hitl_card(hitl_values)))
    prompt_tok = int(token_usage.get("prompt", 0))
    comp_tok = int(token_usage.get("completion", 0))
    items.append(_telemetry_item("JUDGE", prompt_tok, comp_tok, bool(token_usage.get("degraded"))))
    return items
