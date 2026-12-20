"""客服 Agent 只读订单与物流适配器（`cs-01`）。

定义 `OrderPort` 协议与离线 `FakeOrderAdapter`，后续接真实订单库/HTTP API 只需替换适配器，
不需要改动退款门禁与上层编排逻辑。
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from typing import Dict, Optional, Protocol


@dataclass(frozen=True)
class OrderRecord:
    order_id: str
    user_id: str
    status: str  # "paid" | "shipped" | "delivered" | "closed"
    category: str  # "standard" | "perishable" | "custom"
    paid_cents: int
    refunded_cents: int
    delivered_on: Optional[date] = None
    logistics_note: str = ""

    @property
    def refundable_cents(self) -> int:
        return max(0, self.paid_cents - self.refunded_cents)


class OrderPort(Protocol):
    def get_order_for_user(self, order_id: str, user_id: str) -> OrderRecord:
        """按订单号与用户 ID 只读查询；不存在或跨用户时抛出 PermissionError / LookupError。"""


class FakeOrderAdapter:
    """离线测试与教学用内存订单库。"""

    def __init__(self, orders: Dict[str, OrderRecord]) -> None:
        self._orders = dict(orders)

    def get_order_for_user(self, order_id: str, user_id: str) -> OrderRecord:
        cleaned_oid = (order_id or "").strip()
        cleaned_uid = (user_id or "").strip()
        if not cleaned_oid or not cleaned_uid:
            raise PermissionError("缺少订单号或用户身份")
        record = self._orders.get(cleaned_oid)
        if record is None:
            raise LookupError(f"未找到订单: {cleaned_oid}")
        if record.user_id != cleaned_uid:
            raise PermissionError(f"无权访问订单: {cleaned_oid}")
        return record
