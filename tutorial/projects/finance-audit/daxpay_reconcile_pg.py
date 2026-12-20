"""Dax-Pay 真实 PostgreSQL 渠道对账适配器（供财务与审计 Agent 确定性核算）。

严格遵守确定性对账铁律：
- 全程整数“分”（cents）核算，严禁浮点运算或由大模型估算总额。
- 仅读取独立隔离 Schema（默认 ``dax_pay_demo``），绝不修改主仓 ``public`` schema 或 Argus 底座。
"""

from __future__ import annotations

from typing import Any, Dict, List

import psycopg


def reconcile_daxpay_schema(pg_uri: str, *, schema: str = "dax_pay_demo") -> Dict[str, Any]:
    """对 ``dax_pay_demo.pay_normal_order`` 与 ``pay_refund_order`` 执行确定性整数分对账。"""
    with psycopg.connect(pg_uri) as conn:
        paid_stats = conn.execute(
            f"""
            SELECT COUNT(*), COALESCE(SUM(amount), 0)
            FROM {schema}.pay_normal_order
            WHERE status = 'paid' AND deleted = false
            """
        ).fetchone()
        paid_count, paid_cents = int(paid_stats[0] or 0), int(paid_stats[1] or 0)

        refund_stats = conn.execute(
            f"""
            SELECT COUNT(*), COALESCE(SUM(amount), 0)
            FROM {schema}.pay_refund_order
            WHERE status = 'success' AND deleted = false
            """
        ).fetchone()
        refund_count, refund_cents = int(refund_stats[0] or 0), int(refund_stats[1] or 0)

        over_refunded = conn.execute(
            f"""
            SELECT o.order_no, o.amount, COALESCE(SUM(r.amount), 0) AS rf_sum
            FROM {schema}.pay_normal_order o
            JOIN {schema}.pay_refund_order r
              ON r.biz_order_no = o.order_no AND r.status = 'success' AND r.deleted = false
            WHERE o.deleted = false
            GROUP BY o.order_no, o.amount
            HAVING COALESCE(SUM(r.amount), 0) > o.amount
            """
        ).fetchall()

        orphan_refunds = conn.execute(
            f"""
            SELECT r.refund_no, r.biz_order_no, r.amount
            FROM {schema}.pay_refund_order r
            LEFT JOIN {schema}.pay_normal_order o
              ON o.order_no = r.biz_order_no AND o.deleted = false
            WHERE r.status = 'success' AND r.deleted = false AND o.order_no IS NULL
            """
        ).fetchall()

    anomalies: List[str] = []
    for order_no, amount, rf_sum in over_refunded:
        anomalies.append(f"超额退款异常: 订单 {order_no} 实付 {amount} 分但累计退款 {rf_sum} 分")
    for refund_no, biz_order_no, amount in orphan_refunds:
        anomalies.append(f"孤儿退款单异常: 退款单 {refund_no} 引用不存在的订单 {biz_order_no}（{amount} 分）")

    net_cents = paid_cents - refund_cents
    status = "blocked" if anomalies else "done"
    summary = (
        f"Dax-Pay({schema}) 确定性对账完成：已支付订单 {paid_count} 笔共 {paid_cents / 100:.2f} 元，"
        f"成功退款 {refund_count} 笔共 {refund_cents / 100:.2f} 元，净结算 {net_cents / 100:.2f} 元；"
        f"异常项 {len(anomalies)} 笔。"
    )
    if anomalies:
        summary += " 异常明细：" + "; ".join(anomalies[:5])

    return {
        "status": status,
        "schema": schema,
        "paid_count": paid_count,
        "paid_cents": paid_cents,
        "refund_count": refund_count,
        "refund_cents": refund_cents,
        "net_cents": net_cents,
        "anomalies": anomalies,
        "public_reply": summary,
    }
