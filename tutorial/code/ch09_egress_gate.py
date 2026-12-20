"""
源码精读第 9 章配套实验：出口单一通道（EgressGate）与默认拒绝
======================================================================
对应真实源码：
- app/api/egress/policy.py
- app/api/egress/gate.py
运行方式：python tutorial/code/ch09_egress_gate.py（只使用标准库，不调用模型）
"""

from __future__ import annotations
from dataclasses import dataclass
from enum import Enum
from typing import Dict, FrozenSet, List, Optional


class Audience(str, Enum):
    END_USER = "end_user"
    ADMIN = "admin"


class ContentClass(str, Enum):
    ANSWER = "answer"
    PROGRESS = "progress"
    REASONING = "reasoning"
    TOOL_IO = "tool_io"
    DIAGNOSTIC = "diagnostic"


# 唯一策略表（SSOT）：普通用户只看交付正文与进度，管理员全量可见
EGRESS_POLICY: Dict[Audience, FrozenSet[ContentClass]] = {
    Audience.END_USER: frozenset({ContentClass.ANSWER, ContentClass.PROGRESS}),
    Audience.ADMIN: frozenset(ContentClass),
}


@dataclass(frozen=True)
class OutboundItem:
    cls: ContentClass
    data: str
    user_alt: Optional[str] = None  # DIAGNOSTIC 面向普通用户的安全替代提示


class MiniEgressGate:
    """极简版出口单一通道：按受众放行，历史落盘只认 delivered_answer。"""

    def __init__(self, audience: Audience) -> None:
        self.audience = audience
        self._allowed = EGRESS_POLICY[audience]
        self.delivered_answer = ""
        self.dropped_count = 0

    def render(self, item: OutboundItem) -> Optional[str]:
        if item.cls in self._allowed:
            if item.cls is ContentClass.ANSWER:
                # 实际生产还会在此执行整文门禁（剥离表名/SQL 关键字）
                self.delivered_answer += item.data
            return f"[{item.cls.value.upper()}] {item.data}"

        self.dropped_count += 1
        if item.cls is ContentClass.DIAGNOSTIC and item.user_alt:
            return f"[ANSWER] {item.user_alt}"
        return None


def demo() -> None:
    stream_items: List[OutboundItem] = [
        OutboundItem(ContentClass.PROGRESS, "正在核查指标口径..."),
        OutboundItem(ContentClass.REASONING, "Thought: I should query fqz_fymx_test where gend='1'"),
        OutboundItem(ContentClass.TOOL_IO, "SELECT * FROM fqz_fymx_test WHERE gend='1'"),
        OutboundItem(ContentClass.ANSWER, "经核查，六盘水市共发现 3 笔男性患者开具益母草颗粒记录，涉案总金额 32.2 元。"),
        OutboundItem(
            ContentClass.DIAGNOSTIC,
            "ClickHouseTimeoutError at 10.0.0.8:9000",
            user_alt="部分辅助检查暂不可用，请稍后重试。",
        ),
    ]

    # 1. 普通用户视角：思考草稿与 SQL 不会出现在输出中，诊断信息替换为安全提示
    user_gate = MiniEgressGate(Audience.END_USER)
    user_out = [out for item in stream_items if (out := user_gate.render(item)) is not None]
    print("=== 普通用户（END_USER）收到的输出 ===")
    for line in user_out:
        print(" ", line)
    print(f"  -> 拦截内部条目数: {user_gate.dropped_count}")
    print(f"  -> 历史落盘 delivered_answer: {user_gate.delivered_answer}")

    assert all("fqz_fymx_test" not in line and "Thought:" not in line for line in user_out)
    assert user_gate.dropped_count == 3
    assert "32.2 元" in user_gate.delivered_answer and "Thought:" not in user_gate.delivered_answer

    # 2. 管理员视角：全量调试视图可见，但 delivered_answer 依然只记录交付正文
    admin_gate = MiniEgressGate(Audience.ADMIN)
    admin_out = [out for item in stream_items if (out := admin_gate.render(item)) is not None]
    print("\n=== 管理员（ADMIN）收到的调试输出 ===")
    for line in admin_out:
        print(" ", line)
    assert len(admin_out) == len(stream_items)
    assert "Thought:" not in admin_gate.delivered_answer

    print("\n第 9 章出口单一通道 EgressGate 实验全部通过。")


if __name__ == "__main__":
    demo()
