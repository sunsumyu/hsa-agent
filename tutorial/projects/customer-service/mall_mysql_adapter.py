"""macrozheng/mall 真实 MySQL 订单、物流与退货申请适配器（满足客服 Agent ``OrderPort`` 协议）。

严格遵循零耦合原则：
- 仅运行在独立项目 ``tutorial/projects/customer-service/`` 内，不改动 ``app/`` 或 ``cores/``。
- 仅在显式配置 ``CS_MALL_MYSQL_PASSWORD``（或构造传入连接参数）时启用，默认库名 ``mall``。
- 真实读取 ``oms_order`` + ``oms_order_item`` 的物流公司、运单号、发货/签收时间；
- 退款写入使用 ``FOR UPDATE`` 行锁事务校验可退余额，并向 ``oms_order_return_apply`` 写入真实售后退货申请单。
"""

from __future__ import annotations

from datetime import datetime
from decimal import Decimal
from typing import Optional

import pymysql

from orders import OrderRecord

_MALL_STATUS_MAP = {
    0: "pending_pay",
    1: "paid_unshipped",
    2: "shipped",
    3: "delivered",
    4: "closed",
    5: "invalid",
}

_MALL_STATUS_CN = {
    0: "待付款",
    1: "待发货",
    2: "已发货",
    3: "已完成",
    4: "已关闭",
    5: "无效订单",
}


class MallMySQLOrderAdapter:
    """对接 ``macrozheng/mall`` 真实 MySQL ``mall`` 库的订单/物流/售后适配器。"""

    def __init__(
        self,
        *,
        host: str = "127.0.0.1",
        port: int = 3307,
        user: str = "root",
        password: str = "",
        database: str = "mall",
        connect_timeout: int = 5,
    ) -> None:
        self.host = host
        self.port = int(port)
        self.user = user
        self.password = password
        self.database = database
        self.connect_timeout = connect_timeout
        self.backend_name = f"mall_mysql({database})"

    def _connect(self, *, autocommit: bool = True):
        return pymysql.connect(
            host=self.host,
            port=self.port,
            user=self.user,
            password=self.password,
            database=self.database,
            charset="utf8mb4",
            autocommit=autocommit,
            connect_timeout=self.connect_timeout,
            cursorclass=pymysql.cursors.DictCursor,
        )

    @staticmethod
    def _matches_owner(row: dict, user_id: str) -> bool:
        uid = (user_id or "").strip().lower()
        if not uid:
            return False
        member_id = str(row.get("member_id") or "").strip().lower()
        member_username = str(row.get("member_username") or "").strip().lower()
        return uid == member_id or (member_username and uid == member_username)

    def get_order_for_user(self, order_id: str, user_id: str) -> OrderRecord:
        oid = (order_id or "").strip()
        if not oid:
            raise LookupError("订单号不能为空")

        with self._connect(autocommit=True) as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    SELECT id, order_sn, member_id, member_username, status,
                           pay_amount, total_amount, delivery_company, delivery_sn,
                           delivery_time, receive_time, receiver_name, receiver_province,
                           receiver_city, receiver_region
                    FROM oms_order
                    WHERE order_sn = %s AND delete_status = 0
                    LIMIT 1
                    """,
                    (oid,),
                )
                row = cur.fetchone()
                if row is None:
                    raise LookupError(f"未在 mall 订单库中找到订单: {order_id}")

                if not self._matches_owner(row, user_id):
                    raise PermissionError(
                        f"无权访问会员 {row.get('member_username') or row.get('member_id')} 的订单: {oid}"
                    )

                cur.execute(
                    """
                    SELECT product_name, product_quantity
                    FROM oms_order_item
                    WHERE order_id = %s
                    ORDER BY id ASC
                    LIMIT 3
                    """,
                    (row["id"],),
                )
                items = cur.fetchall() or []

                cur.execute(
                    """
                    SELECT COALESCE(SUM(return_amount), 0) AS refunded
                    FROM oms_order_return_apply
                    WHERE order_id = %s AND status IN (0, 1, 2)
                    """,
                    (row["id"],),
                )
                rf_row = cur.fetchone() or {}

        status_code = int(row.get("status") if row.get("status") is not None else -1)
        status_str = _MALL_STATUS_MAP.get(status_code, f"status_{status_code}")
        status_cn = _MALL_STATUS_CN.get(status_code, status_str)

        pay_yuan = Decimal(str(row.get("pay_amount") or row.get("total_amount") or 0))
        paid_cents = int((pay_yuan * 100).to_integral_value())
        refunded_yuan = Decimal(str(rf_row.get("refunded") or 0))
        refunded_cents = int((refunded_yuan * 100).to_integral_value())

        delivery_company = (row.get("delivery_company") or "").strip()
        delivery_sn = (row.get("delivery_sn") or "").strip()
        delivery_time = row.get("delivery_time")
        receive_time = row.get("receive_time")

        item_summary = "、".join(
            f"{it.get('product_name') or '商品'}x{it.get('product_quantity') or 1}" for it in items
        )
        parts = [f"[mall:{status_cn}]"]
        if delivery_company or delivery_sn:
            parts.append(f"快递={delivery_company or '未知'} 运单号={delivery_sn or '无'}")
        else:
            parts.append("尚未发货（暂无运单号）")
        if delivery_time:
            parts.append(f"发货时间={delivery_time}")
        if receive_time:
            parts.append(f"签收时间={receive_time}")
        if item_summary:
            parts.append(f"商品={item_summary}")

        delivered_on = (
            receive_time.date()
            if isinstance(receive_time, datetime)
            else (delivery_time.date() if isinstance(delivery_time, datetime) else None)
        )

        return OrderRecord(
            order_id=str(row["order_sn"]),
            user_id=str(row.get("member_username") or row.get("member_id")),
            status=status_str,
            category="standard",
            paid_cents=paid_cents,
            refunded_cents=refunded_cents,
            delivered_on=delivered_on,
            logistics_note=" | ".join(parts),
        )

    def apply_refund(self, order_id: str, user_id: str, refund_cents: int) -> bool:
        """在 MySQL 行锁事务内校验可退余额并写入 ``oms_order_return_apply`` 售后申请单。"""
        if refund_cents <= 0:
            return False
        oid = (order_id or "").strip()
        if not oid:
            return False

        conn = self._connect(autocommit=False)
        try:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    SELECT id, order_sn, member_id, member_username, status,
                           pay_amount, total_amount, receiver_name, receiver_phone
                    FROM oms_order
                    WHERE order_sn = %s AND delete_status = 0
                    FOR UPDATE
                    """,
                    (oid,),
                )
                row = cur.fetchone()
                if row is None or not self._matches_owner(row, user_id):
                    conn.rollback()
                    return False

                status_code = int(row.get("status") if row.get("status") is not None else -1)
                if status_code not in (1, 2, 3):
                    conn.rollback()
                    return False

                pay_yuan = Decimal(str(row.get("pay_amount") or row.get("total_amount") or 0))
                paid_cents = int((pay_yuan * 100).to_integral_value())
                cur.execute(
                    """
                    SELECT COALESCE(SUM(return_amount), 0) AS refunded
                    FROM oms_order_return_apply
                    WHERE order_id = %s AND status IN (0, 1, 2)
                    """,
                    (row["id"],),
                )
                rf_row = cur.fetchone() or {}
                refunded_cents = int((Decimal(str(rf_row.get("refunded") or 0)) * 100).to_integral_value())
                if paid_cents - refunded_cents < int(refund_cents):
                    conn.rollback()
                    return False

                cur.execute(
                    """
                    SELECT product_id, product_pic, product_name, product_brand,
                           product_attr, product_quantity, product_price, real_amount
                    FROM oms_order_item
                    WHERE order_id = %s
                    ORDER BY id ASC
                    LIMIT 1
                    """,
                    (row["id"],),
                )
                item = cur.fetchone() or {}
                refund_yuan = (Decimal(int(refund_cents)) / Decimal(100)).quantize(Decimal("0.01"))
                cur.execute(
                    """
                    INSERT INTO oms_order_return_apply (
                        order_id, product_id, order_sn, create_time, member_username,
                        return_amount, return_name, return_phone, status,
                        product_pic, product_name, product_brand, product_attr,
                        product_count, product_price, product_real_price,
                        reason, description
                    ) VALUES (
                        %s, %s, %s, NOW(), %s,
                        %s, %s, %s, 0,
                        %s, %s, %s, %s,
                        %s, %s, %s,
                        %s, %s
                    )
                    """,
                    (
                        row["id"],
                        item.get("product_id"),
                        row["order_sn"],
                        row.get("member_username") or str(row.get("member_id")),
                        refund_yuan,
                        row.get("receiver_name") or "",
                        row.get("receiver_phone") or "",
                        item.get("product_pic") or "",
                        item.get("product_name") or "",
                        item.get("product_brand") or "",
                        item.get("product_attr") or "",
                        item.get("product_quantity") or 1,
                        item.get("product_price") or refund_yuan,
                        item.get("real_amount") or refund_yuan,
                        "Argus 客服 Agent 发起退货退款",
                        "由 Argus CustomerServiceGraph 经规则门禁与行锁校验后写入",
                    ),
                )
            conn.commit()
            return True
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

    def get_return_status(self, order_id: str, user_id: str) -> list[dict]:
        """查询订单在 ``oms_order_return_apply`` 中的真实售后退货/退款进度。"""
        # 先复用归属校验，防越权查看他人售后记录
        rec = self.get_order_for_user(order_id, user_id)
        status_cn = {0: "待处理", 1: "退货中", 2: "已完成", 3: "已拒绝"}
        with self._connect(autocommit=True) as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    SELECT id, order_sn, status, return_amount, reason,
                           handle_note, create_time, handle_time
                    FROM oms_order_return_apply
                    WHERE order_sn = %s
                    ORDER BY id DESC
                    LIMIT 10
                    """,
                    (rec.order_id,),
                )
                rows = cur.fetchall() or []
        return [
            {
                "apply_id": int(r["id"]),
                "order_id": str(r.get("order_sn") or rec.order_id),
                "status_code": int(r.get("status") if r.get("status") is not None else -1),
                "status_cn": status_cn.get(int(r.get("status") if r.get("status") is not None else -1), "未知"),
                "return_amount_yuan": float(r.get("return_amount") or 0),
                "reason": str(r.get("reason") or ""),
                "handle_note": str(r.get("handle_note") or ""),
                "create_time": str(r["create_time"]) if r.get("create_time") else "",
                "handle_time": str(r["handle_time"]) if r.get("handle_time") else "",
            }
            for r in rows
        ]
