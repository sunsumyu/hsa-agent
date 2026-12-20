"""只读 MySQL 实例健康巡检适配器（供 IT / DevOps Agent 使用）。

零耦合原则：
- 仅运行在独立项目 ``tutorial/projects/devops-it/`` 内，不改动 ``app/`` 或 ``cores/``。
- 严格只读（仅执行 ``SELECT`` / ``SHOW``），返回版本、延迟、数据库数量与连接数。
"""

from __future__ import annotations

import time
from typing import Any, Dict

import pymysql


def inspect_mysql_health_readonly(
    *,
    host: str = "127.0.0.1",
    port: int = 3307,
    user: str = "root",
    password: str = "",
    connect_timeout: int = 5,
) -> Dict[str, Any]:
    t0 = time.perf_counter()
    conn = pymysql.connect(
        host=host,
        port=int(port),
        user=user,
        password=password,
        charset="utf8mb4",
        autocommit=True,
        connect_timeout=connect_timeout,
    )
    try:
        with conn.cursor() as cur:
            cur.execute("SELECT VERSION()")
            version = str((cur.fetchone() or ["unknown"])[0])
            cur.execute("SHOW DATABASES")
            dbs = [str(r[0]) for r in (cur.fetchall() or [])]
            cur.execute("SHOW GLOBAL STATUS WHERE Variable_name IN ('Threads_connected', 'Uptime')")
            stats = {str(k): int(v) for k, v in (cur.fetchall() or [])}
    finally:
        conn.close()
    latency_ms = round((time.perf_counter() - t0) * 1000, 1)
    return {
        "source": f"mysql({host}:{port})",
        "status": "done",
        "version": version,
        "latency_ms": latency_ms,
        "database_count": len(dbs),
        "databases": dbs,
        "threads_connected": stats.get("Threads_connected", 0),
        "uptime_seconds": stats.get("Uptime", 0),
    }
