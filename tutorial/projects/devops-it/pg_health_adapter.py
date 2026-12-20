"""真实 PostgreSQL 运行健康与表空间只读诊断适配器（供研发与 IT 运维 Agent 使用）。

安全与性能铁律：
- 强制 ``READ ONLY`` 事务 + ``statement_timeout = 3000ms``，零写操作。
- 仅查询系统视图 ``pg_stat_activity``、``pg_database_size``、``pg_class.reltuples``（O(1) 估算）。
"""

from __future__ import annotations

from typing import Any, Dict, List

import psycopg


def inspect_pg_health_readonly(pg_uri: str) -> Dict[str, Any]:
    """只读采集当前 PostgreSQL 数据库连接数、库容量与各业务 Schema 表估算规模。"""
    with psycopg.connect(pg_uri, connect_timeout=3) as conn:
        with conn.transaction():
            conn.execute("SET TRANSACTION READ ONLY")
            conn.execute("SET LOCAL statement_timeout = '3000'")

            db_name, size_bytes = conn.execute(
                "SELECT current_database(), pg_database_size(current_database())"
            ).fetchone()

            conn_stats = dict(
                conn.execute(
                    """
                    SELECT COALESCE(state, 'unknown'), COUNT(*)
                    FROM pg_stat_activity
                    WHERE datname = current_database()
                    GROUP BY 1
                    """
                ).fetchall()
            )

            tables_raw = conn.execute(
                """
                SELECT n.nspname, c.relname, GREATEST(c.reltuples, 0)::bigint
                FROM pg_class c
                JOIN pg_namespace n ON n.oid = c.relnamespace
                WHERE c.relkind = 'r'
                  AND n.nspname NOT IN ('pg_catalog', 'information_schema')
                ORDER BY n.nspname, c.relname
                LIMIT 30
                """
            ).fetchall()

    tables: List[Dict[str, Any]] = [
        {"schema": str(s), "table": str(t), "estimated_rows": int(r)}
        for s, t, r in tables_raw
    ]
    total_conns = sum(int(v) for v in conn_stats.values())
    size_mb = round(int(size_bytes) / (1024 * 1024), 2)

    return {
        "status": "done",
        "database": str(db_name),
        "size_mb": size_mb,
        "total_connections": total_conns,
        "connections_by_state": {str(k): int(v) for k, v in conn_stats.items()},
        "table_count": len(tables),
        "tables": tables,
        "public_reply": (
            f"PostgreSQL({db_name}) 只读巡检完成：库容量 {size_mb:.2f} MB，"
            f"当前连接 {total_conns} 个，可见业务表 {len(tables)} 张。"
        ),
    }
