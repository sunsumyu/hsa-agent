"""JZO2O 真实 PostgreSQL 供应商名录适配器（供采购与供应链 Agent 准入与冻结校验）。

严格遵守零耦合原则：
- 仅只读查询独立隔离 Schema（默认 ``jzo2o_demo``），绝不触碰主仓 ``public`` schema 或 Argus 底座。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Dict, List

import psycopg


@dataclass(frozen=True)
class Jzo2oVendorRecord:
    code: str
    name: str
    provider_type: int  # 2=个人服务人员, 3=合作机构
    status: int         # 0=正常准入, 1=冻结/禁采


class Jzo2oVendorPostgresAdapter:
    """对接 JZO2O ``serve_provider`` 的只读 PostgreSQL 供应商准入适配器。"""

    def __init__(self, pg_uri: str, *, schema: str = "jzo2o_demo") -> None:
        self.pg_uri = pg_uri
        self.schema = schema

    def list_vendors(self) -> List[Dict[str, Any]]:
        with psycopg.connect(self.pg_uri, connect_timeout=3) as conn:
            with conn.transaction():
                conn.execute("SET TRANSACTION READ ONLY")
                conn.execute("SET LOCAL statement_timeout = '3000'")
                rows = conn.execute(
                    f"""
                    SELECT code, name, type, status
                    FROM {self.schema}.serve_provider
                    WHERE is_deleted = 0
                    ORDER BY id ASC
                    """
                ).fetchall()
        return [
            {
                "code": str(r[0] or ""),
                "name": str(r[1] or ""),
                "provider_type": int(r[2]),
                "status": int(r[3]),
                "approved": int(r[3]) == 0,
                "blacklisted": int(r[3]) != 0,
            }
            for r in rows
        ]

    def get_vendor(self, code_or_name: str) -> Jzo2oVendorRecord:
        key = (code_or_name or "").strip()
        if not key:
            raise LookupError("供应商编码或名称不能为空")
        with psycopg.connect(self.pg_uri, connect_timeout=3) as conn:
            with conn.transaction():
                conn.execute("SET TRANSACTION READ ONLY")
                conn.execute("SET LOCAL statement_timeout = '3000'")
                row = conn.execute(
                    f"""
                    SELECT code, name, type, status
                    FROM {self.schema}.serve_provider
                    WHERE (code = %s OR name = %s) AND is_deleted = 0
                    LIMIT 1
                    """,
                    (key, key),
                ).fetchone()
        if row is None:
            raise LookupError(f"未在 JZO2O 供应商库中找到: {code_or_name}")
        return Jzo2oVendorRecord(
            code=str(row[0] or ""),
            name=str(row[1] or ""),
            provider_type=int(row[2]),
            status=int(row[3]),
        )
