"""
app/api/egress/contracts.py
===========================
[出口门禁 / Matt Pocock Deep Module] 出站内容分级契约

核心契约：
1. Audience — 服务端确认的受众，是特权的唯一依据
2. ContentClass — 出站内容级别，按来源确定，不靠内容猜测
3. OutboundItem — 带级别的出站条目，协调器与出口门禁之间唯一的数据形态
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum
from typing import Any, Optional

from app.api.events.sse_contract import SSEEventType


class Audience(str, Enum):
    END_USER = "end_user"  # 普通用户（默认值：无法确认特权时一律按此处理）
    ADMIN = "admin"        # 管理员调试视图（由服务端令牌或本机直连确认）


class ContentClass(str, Enum):
    ANSWER = "answer"                        # 交付正文：报告节点输出、人工复核卡片、法律意见
    PROGRESS = "progress"                    # 阶段状态：已登记节点的展示名
    TITLE = "title"                          # 会话标题
    CONTROL = "control"                      # 流控信令
    REASONING = "reasoning"                  # 模型原始思维链
    NODE_INTERMEDIATE = "node_intermediate"  # 非交付节点的中间文本
    TOOL_IO = "tool_io"                      # 工具出入参、SQL、表结构、3D 联动帧
    TELEMETRY = "telemetry"                  # Token 与成本遥测
    DIAGNOSTIC = "diagnostic"                # 引擎型号、原始异常、降级原因


class Transport(str, Enum):
    TYPED_SSE = "typed_sse"        # 强类型 SSE（event: / data: 帧）
    LEGACY_INBAND = "legacy"       # 历史带内暗号（[[[...]]] 标签与 ::: 容器）
    LEGAL_JSON = "legal_json"      # /legal/chat 的 data: {json} 帧


@dataclass
class OutboundItem:
    """一条带级别的出站条目。

    event / data: 强类型 SSE 的事件类型与载荷；event 为 None 表示该条目没有 SSE 形态。
    legacy: 带内暗号格式下的既定渲染；为 None 表示 legacy 下按事件类型推导或不渲染。
    user_alt: DIAGNOSTIC 条目面向普通用户的替代载荷（未提供则对普通用户整条拦截）。
    """

    cls: ContentClass
    event: Optional[SSEEventType] = None
    data: Any = None
    legacy: Optional[str] = None
    user_alt: Optional[str] = None

    @classmethod
    def answer(cls, text: str) -> "OutboundItem":
        """交付正文（两种传输形态下均为原文，放行前由门禁做整文过滤）。"""
        return cls(ContentClass.ANSWER, SSEEventType.MESSAGE, text, text)

    @classmethod
    def progress(cls, data: Any, legacy: Optional[str] = None) -> "OutboundItem":
        return cls(ContentClass.PROGRESS, SSEEventType.STATUS, data, legacy)

    @classmethod
    def thought(cls, content_class: ContentClass, node: str, text: str) -> "OutboundItem":
        """思维链或中间节点文本（仅 REASONING / NODE_INTERMEDIATE 两个级别合法）。"""
        return cls(content_class, SSEEventType.THOUGHT, {"node": node, "text": text}, text)

    @classmethod
    def title(cls, session_id: str, title: str, title_source: str = "fallback") -> "OutboundItem":
        return cls(
            ContentClass.TITLE,
            SSEEventType.SESSION_TITLE,
            {"session_id": session_id, "title": title, "title_source": title_source},
        )

    @classmethod
    def control(cls) -> "OutboundItem":
        return cls(ContentClass.CONTROL, SSEEventType.DONE, "[DONE]")
