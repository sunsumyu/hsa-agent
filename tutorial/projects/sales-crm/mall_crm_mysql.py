"""macrozheng/mall 真实 MySQL 会员与等级只读适配器（供销售与 CRM Agent 使用）。

零耦合原则：
- 仅运行在独立项目 ``tutorial/projects/sales-crm/`` 内，不改动 ``app/`` 或 ``cores/``。
- 严格只读 + 脱敏：永不返回 ``password``，手机号自动中间四位掩码。
"""

from __future__ import annotations

from typing import Any, Dict, List

import pymysql


def _mask_phone(phone: str) -> str:
    p = (phone or "").strip()
    if len(p) >= 7:
        return f"{p[:3]}****{p[-4:]}"
    return "***" if p else ""


def list_mall_members(
    *,
    host: str = "127.0.0.1",
    port: int = 3307,
    user: str = "root",
    password: str = "",
    database: str = "mall",
    limit: int = 20,
    connect_timeout: int = 5,
) -> List[Dict[str, Any]]:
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
            cur.execute(
                """
                SELECT m.id,
                       m.username,
                       m.nickname,
                       m.phone,
                       m.status,
                       m.city,
                       m.integration,
                       m.growth,
                       COALESCE(l.name, '普通会员') AS level_name
                FROM ums_member m
                LEFT JOIN ums_member_level l ON l.id = m.member_level_id
                ORDER BY m.id ASC
                LIMIT %s
                """,
                (safe_limit,),
            )
            rows = cur.fetchall() or []
    finally:
        conn.close()

    return [
        {
            "id": int(r["id"]),
            "username": str(r.get("username") or ""),
            "nickname": str(r.get("nickname") or ""),
            "masked_phone": _mask_phone(str(r.get("phone") or "")),
            "status": int(r.get("status") if r.get("status") is not None else 0),
            "city": str(r.get("city") or ""),
            "level_name": str(r.get("level_name") or "普通会员"),
            "integration": int(r.get("integration") or 0),
            "growth": int(r.get("growth") or 0),
        }
        for r in rows
    ]
