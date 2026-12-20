"""jzo2o-customer 真实 MySQL 员工花名册（``institution_staff``）只读脱敏适配器。

零耦合原则：
- 仅运行在独立项目 ``tutorial/projects/hr/`` 内，不改动 ``app/`` 或 ``cores/``。
- 严格只读 + PII 脱敏：手机号、证件号仅返回掩码值，绝不返回明文。
"""

from __future__ import annotations

from typing import Any, Dict, List

import pymysql


def _mask_phone(phone: str) -> str:
    p = (phone or "").strip()
    return f"{p[:3]}****{p[-4:]}" if len(p) >= 7 else ("***" if p else "")


def _mask_id_card(val: str) -> str:
    s = (val or "").strip()
    return f"{s[:4]}****{s[-4:]}" if len(s) >= 8 else ("***" if s else "")


def list_jzo2o_mysql_staff(
    *,
    host: str = "127.0.0.1",
    port: int = 3307,
    user: str = "root",
    password: str = "",
    database: str = "jzo2o-customer",
    connect_timeout: int = 5,
) -> List[Dict[str, Any]]:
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
                SELECT id, code, name, phone, id_card_no, is_deleted
                FROM institution_staff
                ORDER BY id ASC
                LIMIT 100
                """
            )
            rows = cur.fetchall() or []
    finally:
        conn.close()

    return [
        {
            "id": int(r["id"]),
            "code": str(r.get("code") or ""),
            "name": str(r.get("name") or ""),
            "masked_phone": _mask_phone(str(r.get("phone") or "")),
            "masked_id_card": _mask_id_card(str(r.get("id_card_no") or "")),
            "is_deleted": int(r.get("is_deleted") or 0),
            "active": int(r.get("is_deleted") or 0) == 0,
        }
        for r in rows
    ]
