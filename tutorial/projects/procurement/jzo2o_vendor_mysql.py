"""jzo2o-customer 真实 MySQL 供应商（``serve_provider``，515 行）只读适配器。

零耦合原则：
- 仅运行在独立项目 ``tutorial/projects/procurement/`` 内，不改动 ``app/`` 或 ``cores/``。
- 严格只读 + 脱敏：永不返回密码/手机号等敏感字段，将 ``status`` 映射为准入/拉黑标记。
"""

from __future__ import annotations

from typing import Any, Dict, List

import pymysql


def list_jzo2o_mysql_vendors(
    *,
    host: str = "127.0.0.1",
    port: int = 3307,
    user: str = "root",
    password: str = "",
    database: str = "jzo2o-customer",
    limit: int = 20,
    connect_timeout: int = 5,
) -> Dict[str, Any]:
    safe_limit = max(1, min(int(limit), 100))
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
            cur.execute("SELECT COUNT(*) AS cnt FROM serve_provider")
            total = int((cur.fetchone() or {}).get("cnt") or 0)
            cur.execute(
                """
                SELECT id, code, name, type, status, score, good_level_rate
                FROM serve_provider
                ORDER BY id ASC
                LIMIT %s
                """,
                (safe_limit,),
            )
            rows = cur.fetchall() or []
    finally:
        conn.close()

    vendors: List[Dict[str, Any]] = [
        {
            "id": int(r["id"]),
            "code": str(r.get("code") or r["id"]),
            "name": str(r.get("name") or ""),
            "provider_type": int(r.get("type") if r.get("type") is not None else -1),
            "status": int(r.get("status") if r.get("status") is not None else -1),
            "approved": int(r.get("status") if r.get("status") is not None else -1) == 0,
            "blacklisted": int(r.get("status") if r.get("status") is not None else -1) != 0,
            "score": float(r["score"]) if r.get("score") is not None else None,
        }
        for r in rows
    ]
    return {"source": f"jzo2o-customer(mysql:{database})", "total_count": total, "vendors": vendors}
