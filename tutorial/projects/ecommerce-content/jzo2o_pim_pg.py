"""JZO2O 真实 PostgreSQL 商品中心（PIM）适配器（供电商与内容运营 Agent 校验权威标价与上架状态）。

严格遵守零耦合原则：
- 仅读取独立隔离 Schema（默认 ``jzo2o_demo``），绝不触碰主仓 ``public`` schema 或 Argus 底座。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Dict, List

import psycopg


@dataclass(frozen=True)
class Jzo2oSkuRecord:
    code: str
    name: str
    reference_price_yuan: float
    active_status: int
    description: str


class Jzo2oPimPostgresAdapter:
    """对接 JZO2O ``serve_item`` 的真实 PostgreSQL PIM 适配器。"""

    def __init__(self, pg_uri: str, *, schema: str = "jzo2o_demo") -> None:
        self.pg_uri = pg_uri
        self.schema = schema

    def list_catalog(self) -> List[Dict[str, Any]]:
        with psycopg.connect(self.pg_uri) as conn:
            rows = conn.execute(
                f"""
                SELECT code, name, reference_price, active_status, COALESCE(description, '')
                FROM {self.schema}.serve_item
                ORDER BY id ASC
                """
            ).fetchall()
        return [
            {
                "code": str(r[0]),
                "name": str(r[1]),
                "reference_price_yuan": float(r[2]),
                "active_status": int(r[3]),
                "description": str(r[4]),
            }
            for r in rows
        ]

    def get_sku(self, sku_or_name: str) -> Jzo2oSkuRecord:
        key = (sku_or_name or "").strip()
        if not key:
            raise LookupError("SKU 编码或名称不能为空")
        with psycopg.connect(self.pg_uri) as conn:
            row = conn.execute(
                f"""
                SELECT code, name, reference_price, active_status, COALESCE(description, '')
                FROM {self.schema}.serve_item
                WHERE code = %s OR name = %s
                LIMIT 1
                """,
                (key, key),
            ).fetchone()
        if row is None:
            raise LookupError(f"未在 JZO2O 商品中心找到服务项: {sku_or_name}")
        return Jzo2oSkuRecord(
            code=str(row[0]),
            name=str(row[1]),
            reference_price_yuan=float(row[2]),
            active_status=int(row[3]),
            description=str(row[4]),
        )
