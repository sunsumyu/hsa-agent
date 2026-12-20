"""macrozheng/mall 真实 MySQL 订单与售后退款确定性对账适配器。

零耦合原则：
- 仅运行在独立项目 ``tutorial/projects/finance-audit/`` 内，不改动 ``app/`` 或 ``cores/``。
- 严格 ``READ ONLY`` 语义（仅 SELECT），使用 ``Decimal`` 确定性核算 ``oms_order`` 与 ``oms_order_return_apply``。
"""

from __future__ import annotations

from decimal import Decimal
from typing import Any, Dict, List

import pymysql


def reconcile_mall_mysql(
    *,
    host: str = "127.0.0.1",
    port: int = 3307,
    user: str = "root",
    password: str = "",
    database: str = "mall",
    connect_timeout: int = 5,
) -> Dict[str, Any]:
    """确定性核对 ``mall.oms_order`` 与 ``mall.oms_order_return_apply`` 的金额与超退异常。"""
    conn = pymysql.connect(
        host=host,
        port=int(port),
        user=user,
        password=password,
        database=database,
        charset="utf8mb4",
        autocommit=True,
        connect_timeout=connect_timeout,
        cursorclass=pymysql.cursors.DictCursor,
    )
    try:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT COUNT(*) AS total_orders,
                       SUM(CASE WHEN status IN (1, 2, 3) THEN 1 ELSE 0 END) AS paid_orders,
                       COALESCE(SUM(CASE WHEN status IN (1, 2, 3) THEN pay_amount ELSE 0 END), 0) AS paid_total
                FROM oms_order
                WHERE delete_status = 0
                """
            )
            order_agg = cur.fetchone() or {}

            cur.execute(
                """
                SELECT COUNT(*) AS total_returns,
                       SUM(CASE WHEN status IN (0, 1, 2) THEN 1 ELSE 0 END) AS active_returns,
                       COALESCE(SUM(CASE WHEN status IN (0, 1, 2) THEN return_amount ELSE 0 END), 0) AS return_total
                FROM oms_order_return_apply
                """
            )
            ret_agg = cur.fetchone() or {}

            cur.execute(
                """
                SELECT o.order_sn,
                       o.pay_amount,
                       COALESCE(SUM(r.return_amount), 0) AS refunded_amount
                FROM oms_order o
                LEFT JOIN oms_order_return_apply r
                  ON r.order_id = o.id AND r.status IN (0, 1, 2)
                WHERE o.delete_status = 0
                GROUP BY o.id, o.order_sn, o.pay_amount
                HAVING refunded_amount > o.pay_amount
                LIMIT 20
                """
            )
            anomalies: List[Dict[str, Any]] = [
                {
                    "order_sn": str(r["order_sn"]),
                    "pay_amount_yuan": float(r["pay_amount"] or 0),
                    "refunded_amount_yuan": float(r["refunded_amount"] or 0),
                }
                for r in (cur.fetchall() or [])
            ]
    finally:
        conn.close()

    paid_total = Decimal(str(order_agg.get("paid_total") or 0)).quantize(Decimal("0.01"))
    return_total = Decimal(str(ret_agg.get("return_total") or 0)).quantize(Decimal("0.01"))
    net_total = (paid_total - return_total).quantize(Decimal("0.01"))
    status = "flagged" if anomalies else "ok"
    reply = (
        f"已完成 macrozheng/mall（MySQL `{database}`）确定性对账："
        f"有效已付订单 {int(order_agg.get('paid_orders') or 0)} 笔（合计 {paid_total} 元），"
        f"有效售后退货申请 {int(ret_agg.get('active_returns') or 0)} 笔（合计 {return_total} 元），"
        f"净额 {net_total} 元，超退异常 {len(anomalies)} 笔。"
    )
    return {
        "source": f"macrozheng/mall(mysql:{database})",
        "status": status,
        "total_orders": int(order_agg.get("total_orders") or 0),
        "paid_orders": int(order_agg.get("paid_orders") or 0),
        "paid_total_yuan": float(paid_total),
        "total_returns": int(ret_agg.get("total_returns") or 0),
        "active_returns": int(ret_agg.get("active_returns") or 0),
        "return_total_yuan": float(return_total),
        "net_total_yuan": float(net_total),
        "anomalies": anomalies,
        "public_reply": reply,
    }
