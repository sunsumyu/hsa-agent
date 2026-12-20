"""JZO2O 真实 PostgreSQL 合作机构/客户适配器（供销售与营销 CRM Agent 查询与报价）。

严格遵守零耦合与隐私保护原则：
- 仅读取独立隔离 Schema（默认 ``jzo2o_demo``），绝不触碰主仓 ``public`` schema。
- 严禁查询密码字段，手机号自动脱敏为 ``138****5678``。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Dict, List

import psycopg


def _mask_phone(phone: str) -> str:
    p = (phone or "").strip()
    if len(p) >= 7:
        return f"{p[:3]}****{p[-4:]}"
    return "[已脱敏]"


@dataclass(frozen=True)
class Jzo2oProviderRecord:
    code: str
    name: str
    provider_type: int  # 2=个人服务人员, 3=合作机构
    status: int         # 0=正常, 1=冻结
    masked_phone: str


class Jzo2oCrmPostgresAdapter:
    """对接 JZO2O ``serve_provider`` 的真实 PostgreSQL CRM 客户适配器。"""

    def __init__(self, pg_uri: str, *, schema: str = "jzo2o_demo") -> None:
        self.pg_uri = pg_uri
        self.schema = schema

    def list_providers(self) -> List[Dict[str, Any]]:
        with psycopg.connect(self.pg_uri) as conn:
            rows = conn.execute(
                f"""
                SELECT code, name, type, status, COALESCE(phone, '')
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
                "masked_phone": _mask_phone(str(r[4] or "")),
            }
            for r in rows
        ]

    def get_provider(self, code_or_name: str) -> Jzo2oProviderRecord:
        key = (code_or_name or "").strip()
        if not key:
            raise LookupError("机构编码或名称不能为空")
        with psycopg.connect(self.pg_uri) as conn:
            row = conn.execute(
                f"""
                SELECT code, name, type, status, COALESCE(phone, '')
                FROM {self.schema}.serve_provider
                WHERE (code = %s OR name = %s) AND is_deleted = 0
                LIMIT 1
                """,
                (key, key),
            ).fetchone()
        if row is None:
            raise LookupError(f"未在 JZO2O 客户库中找到合作方: {code_or_name}")
        return Jzo2oProviderRecord(
            code=str(row[0] or ""),
            name=str(row[1] or ""),
            provider_type=int(row[2]),
            status=int(row[3]),
            masked_phone=_mask_phone(str(row[4] or "")),
        )
