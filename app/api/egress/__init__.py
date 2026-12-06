"""
app/api/egress/__init__.py
==========================
[出口门禁 / Matt Pocock Deep Module] 出站内容唯一出口

对外接缝：
1. resolve_audience(request) — 服务端确认受众（特权的唯一依据）
2. EgressGate — 唯一负责「放行与否」与「协议帧渲染」的深模块
3. filter_answer_text — 非流式 JSON 出口（历史、标题、话题）的文本字段整文门禁，与流式出口同一档位
4. OutboundItem / ContentClass — 协调器与门禁之间唯一的数据契约
5. register_plane_guard(app) — 用户面 / 运维面路由分面的唯一执行点

死门禁（AGENTS.md 第 6 条）：任何发往客户端的内容必须以 OutboundItem 交给 EgressGate，
或经 filter_answer_text 过滤；严禁在包外构造 SSE 帧或带内暗号帧，严禁在包外对响应文本做过滤或读取 X-User-Role。
"""

from app.api.egress.audience import log_admin_trust_mode, resolve_audience
from app.api.egress.contracts import Audience, ContentClass, OutboundItem, Transport
from app.api.egress.errors import internal_error_text, user_facing_error, user_safe_result
from app.api.egress.gate import EgressGate, filter_answer_text, history_messages_for_client
from app.api.egress.policy import DELIVERABLE_NODES, legacy_frame_class
from app.api.egress.route_guard import register_plane_guard

__all__ = [
    "Audience",
    "ContentClass",
    "DELIVERABLE_NODES",
    "EgressGate",
    "OutboundItem",
    "Transport",
    "filter_answer_text",
    "history_messages_for_client",
    "internal_error_text",
    "log_admin_trust_mode",
    "legacy_frame_class",
    "register_plane_guard",
    "resolve_audience",
    "user_facing_error",
    "user_safe_result",
]
