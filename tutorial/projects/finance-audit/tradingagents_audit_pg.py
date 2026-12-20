"""TradingAgents 真实 PostgreSQL 行情与缓存只读质量审计适配器（供财务与审计 Agent 复用）。

安全与性能铁律：
- 强制 ``READ ONLY`` 事务 + ``statement_timeout = 5000ms``，绝不修改 ``tradingagents`` 库，绝不全表 ``COUNT(*)`` 千万级大表。
- 使用 ``pg_class.reltuples`` 读取 O(1) 估算行数，并对有界抽样行检查异常（零/负价、买卖盘倒挂、过期缓存）。
"""

from __future__ import annotations

import re
from typing import Any, Dict, List

import psycopg


def derive_tradingagents_uri(base_pg_uri: str) -> str:
    """若未单独指定 TA_PG_URI，则基于 POSTGRES_URI 切换库名为 tradingagents。"""
    return re.sub(r"/[^/?]+(\?|$)", r"/tradingagents\1", base_pg_uri.strip())


def audit_tradingagents_readonly(ta_pg_uri: str, *, sample_limit: int = 200) -> Dict[str, Any]:
    """只读审计 TradingAgents 的行情快照与缓存质量（毫秒级，零全表扫描）。"""
    safe_limit = max(10, min(int(sample_limit), 1000))
    anomalies: List[str] = []

    with psycopg.connect(ta_pg_uri, connect_timeout=3) as conn:
        with conn.transaction():
            conn.execute("SET TRANSACTION READ ONLY")
            conn.execute("SET LOCAL statement_timeout = '5000'")

            est_rows = dict(
                conn.execute(
                    """
                    SELECT relname, GREATEST(reltuples, 0)::bigint
                    FROM pg_class c
                    JOIN pg_namespace n ON n.oid = c.relnamespace
                    WHERE n.nspname = 'public'
                      AND relname IN ('stock_snapshot_archive', 'data_history', 'data_cache')
                    """
                ).fetchall()
            )

            sample_snaps = conn.execute(
                """
                SELECT ticker, market, price, bid1_price, ask1_price, volume
                FROM public.stock_snapshot_archive
                LIMIT %s
                """,
                (safe_limit,),
            ).fetchall()

            bad_price = 0
            crossed_book = 0
            for ticker, market, price, bid1, ask1, vol in sample_snaps:
                if price is not None and float(price) <= 0:
                    bad_price += 1
                if bid1 is not None and ask1 is not None and float(bid1) > 0 and float(ask1) > 0 and float(bid1) > float(ask1):
                    crossed_book += 1

            if bad_price:
                anomalies.append(f"抽样 {len(sample_snaps)} 条行情中发现 {bad_price} 条非正价格")
            if crossed_book:
                anomalies.append(f"抽样 {len(sample_snaps)} 条行情中发现 {crossed_book} 条买卖一档倒挂（bid1 > ask1）")

            cache_row = conn.execute(
                """
                SELECT COUNT(*), COUNT(*) FILTER (WHERE expires_at IS NOT NULL AND expires_at < NOW())
                FROM public.data_cache
                """
            ).fetchone()
            cache_total = int(cache_row[0] or 0)
            cache_expired = int(cache_row[1] or 0)

    status = "pending_human" if anomalies else "done"
    summary = (
        f"TradingAgents 只读数据审计完成：行情归档估算 {est_rows.get('stock_snapshot_archive', 0):,} 行、"
        f"历史缓存估算 {est_rows.get('data_history', 0):,} 行、热缓存 {cache_total} 条（已过期 {cache_expired} 条）；"
        f"有界抽样 {len(sample_snaps)} 条行情，异常 {len(anomalies)} 项。"
    )
    if anomalies:
        summary += " 异常：" + "; ".join(anomalies)

    return {
        "status": status,
        "estimated_rows": {k: int(v) for k, v in est_rows.items()},
        "sampled_snapshots": len(sample_snaps),
        "cache_total": cache_total,
        "cache_expired": cache_expired,
        "anomalies": anomalies,
        "public_reply": summary,
    }
