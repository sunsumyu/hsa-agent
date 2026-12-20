"""JZO2O 真实 PostgreSQL 机构员工档案适配器（供 HR Agent 读取与 PII 脱敏校验）。

严格遵守零耦合与隐私保护原则：
- 仅只读查询独立隔离 Schema（默认 ``jzo2o_demo``），绝不触碰主仓 ``public`` schema 或 Argus 底座。
- 出站强制二次脱敏手机号与身份证号。
"""

from __future__ import annotations

from typing import Any, Dict, List

import psycopg


def _mask_phone(val: str) -> str:
    s = (val or "").strip()
    if "****" in s:
        return s
    if len(s) >= 7:
        return f"{s[:3]}****{s[-4:]}"
    return "[已脱敏]"


def _mask_id_card(val: str) -> str:
    s = (val or "").strip()
    if "****" in s:
        return s
    if len(s) >= 10:
        return f"{s[:4]}**********{s[-4:]}"
    return "[已脱敏]"


class Jzo2oStaffPostgresAdapter:
    """对接 JZO2O ``institution_staff`` 的只读 PostgreSQL HR 员工档案适配器。"""

    def __init__(self, pg_uri: str, *, schema: str = "jzo2o_demo") -> None:
        self.pg_uri = pg_uri
        self.schema = schema

    def list_staff(self) -> List[Dict[str, Any]]:
        with psycopg.connect(self.pg_uri, connect_timeout=3) as conn:
            with conn.transaction():
                conn.execute("SET TRANSACTION READ ONLY")
                conn.execute("SET LOCAL statement_timeout = '3000'")
                rows = conn.execute(
                    f"""
                    SELECT code, name, COALESCE(phone, ''), COALESCE(id_card_no, ''), institution_id
                    FROM {self.schema}.institution_staff
                    WHERE is_deleted = 0
                    ORDER BY id ASC
                    """
                ).fetchall()
        return [
            {
                "code": str(r[0] or ""),
                "name": str(r[1] or ""),
                "masked_phone": _mask_phone(str(r[2] or "")),
                "masked_id_card": _mask_id_card(str(r[3] or "")),
                "institution_id": str(r[4]),
            }
            for r in rows
        ]
