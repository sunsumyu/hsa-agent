"""Dax-Pay 真实 PostgreSQL 订单与退款表适配器（满足客服 Agent ``OrderPort`` 协议）。

严格遵循零耦合原则：
- 仅运行在独立项目 ``tutorial/projects/customer-service/`` 内，不改动 ``app/`` 或 ``cores/``。
- 读写独立隔离 Schema（默认 ``dax_pay_demo``），绝不触碰主仓 ``public`` schema。
- 仅在显式配置 ``CS_DAXPAY_PG_URI`` 或构造传入 ``pg_uri`` 时启用，离线默认仍为 SQLite。
"""

from __future__ import annotations

import secrets
import time
from datetime import datetime, timezone
from typing import Optional

import psycopg

from orders import OrderRecord


class DaxPayPostgresOrderAdapter:
    """对接 Dax-Pay ``pay_normal_order`` + ``pay_refund_order`` 的真实 PostgreSQL 适配器。"""

    def __init__(self, pg_uri: str, *, schema: str = "dax_pay_demo") -> None:
        self.pg_uri = pg_uri
        self.schema = schema
        self.backend_name = f"daxpay_postgres({schema})"

    def get_order_for_user(self, order_id: str, user_id: str) -> OrderRecord:
        oid = (order_id or "").strip().upper()
        uid = (user_id or "").strip()
        if not oid:
            raise LookupError("订单号不能为空")

        with psycopg.connect(self.pg_uri) as conn:
            row = conn.execute(
                f"""
                SELECT order_no, mch_no, status, amount, title, pay_time, channel
                FROM {self.schema}.pay_normal_order
                WHERE (UPPER(order_no) = %s OR UPPER(biz_order_no) = %s) AND deleted = false
                LIMIT 1
                """,
                (oid, oid),
            ).fetchone()

            if row is None:
                raise LookupError(f"未在 Dax-Pay 中找到订单: {order_id}")

            order_no, mch_no, status, amount, title, pay_time, channel = row
            if mch_no != uid:
                raise PermissionError(f"无权访问商户 {mch_no} 的订单: {order_no}")

            refunded_row = conn.execute(
                f"""
                SELECT COALESCE(SUM(amount), 0)
                FROM {self.schema}.pay_refund_order
                WHERE biz_order_no = %s AND status IN ('success', 'progress') AND deleted = false
                """,
                (order_no,),
            ).fetchone()
            refunded_cents = int(refunded_row[0] or 0) if refunded_row else 0

        delivered_on = pay_time.date() if pay_time is not None else None
        note = f"[Dax-Pay {channel or 'unknown'}] {title or ''} | 支付状态={status}"
        return OrderRecord(
            order_id=str(order_no),
            user_id=str(mch_no),
            status=str(status),
            category="standard",
            paid_cents=int(amount),
            refunded_cents=refunded_cents,
            delivered_on=delivered_on,
            logistics_note=note,
        )

    def apply_refund(self, order_id: str, user_id: str, refund_cents: int) -> bool:
        """在 PostgreSQL 行锁事务内校验余额并向 ``pay_refund_order`` 写入真实退款单。"""
        if refund_cents <= 0:
            return False
        oid = (order_id or "").strip().upper()
        uid = (user_id or "").strip()

        with psycopg.connect(self.pg_uri, autocommit=False) as conn:
            row = conn.execute(
                f"""
                SELECT id, order_no, biz_order_no, app_id, mch_no, status, amount, title, channel, product
                FROM {self.schema}.pay_normal_order
                WHERE (UPPER(order_no) = %s OR UPPER(biz_order_no) = %s) AND deleted = false
                FOR UPDATE
                """,
                (oid, oid),
            ).fetchone()
            if row is None:
                return False

            _, order_no, biz_order_no, app_id, mch_no, status, amount, title, channel, product = row
            if mch_no != uid or status != "paid":
                return False

            already = conn.execute(
                f"""
                SELECT COALESCE(SUM(amount), 0)
                FROM {self.schema}.pay_refund_order
                WHERE biz_order_no = %s AND status IN ('success', 'progress') AND deleted = false
                """,
                (order_no,),
            ).fetchone()
            refunded_so_far = int(already[0] or 0) if already else 0
            if int(amount) - refunded_so_far < int(refund_cents):
                return False

            now = datetime.now(timezone.utc)
            new_id = int(time.time() * 1_000_000) + secrets.randbelow(1000)
            refund_no = f"RF-ARGUS-{secrets.token_hex(6).upper()}"
            conn.execute(
                f"""
                INSERT INTO {self.schema}.pay_refund_order (
                    id, app_id, refund_no, biz_refund_no, title, trade_no, biz_order_no,
                    amount, order_amount, currency, reason, status, finish_time,
                    channel, product, mch_no, create_time, version, deleted
                ) VALUES (
                    %s, %s, %s, %s, %s, %s, %s,
                    %s, %s, 'CNY', 'Argus客服Agent审批通过退款', 'success', %s,
                    %s, %s, %s, %s, 0, false
                )
                """,
                (
                    new_id,
                    app_id,
                    refund_no,
                    refund_no,
                    str(title or "客服退款")[:100],
                    order_no,
                    order_no,
                    int(refund_cents),
                    int(amount),
                    now,
                    channel,
                    product,
                    mch_no,
                    now,
                ),
            )
            conn.commit()
            return True
