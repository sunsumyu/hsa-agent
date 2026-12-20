"""macrozheng/mall 真实 MySQL 商品库（``pms_product``）适配器。

零耦合原则：
- 仅运行在独立项目 ``tutorial/projects/ecommerce-content/`` 内，不改动 ``app/`` 或 ``cores/``。
- 仅在显式配置 ``ECOM_MALL_MYSQL_PASSWORD``（或构造传入参数）时启用，默认库名 ``mall``。
- 提供只读商品列表查询与单品价格/上架状态核验，供文案合规审查与价格一致性门禁使用。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Dict, List

import pymysql


@dataclass(frozen=True)
class MallProductRecord:
    id: int
    product_sn: str
    name: str
    brand_name: str
    category_name: str
    price_yuan: float
    stock: int
    publish_status: int


class MallPimMySQLAdapter:
    """对接 ``macrozheng/mall`` ``mall.pms_product`` 的只读商品目录适配器。"""

    def __init__(
        self,
        *,
        host: str = "127.0.0.1",
        port: int = 3307,
        user: str = "root",
        password: str = "",
        database: str = "mall",
        connect_timeout: int = 5,
    ) -> None:
        self.host = host
        self.port = int(port)
        self.user = user
        self.password = password
        self.database = database
        self.connect_timeout = connect_timeout
        self.backend_name = f"mall_mysql({database})"

    def _connect(self):
        return pymysql.connect(
            host=self.host,
            port=self.port,
            user=self.user,
            password=self.password,
            database=self.database,
            charset="utf8mb4",
            autocommit=True,
            connect_timeout=self.connect_timeout,
            cursorclass=pymysql.cursors.DictCursor,
        )

    def list_catalog(self, limit: int = 20) -> List[Dict]:
        safe_limit = max(1, min(int(limit), 100))
        with self._connect() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    SELECT id, product_sn, name, brand_name, product_category_name,
                           price, stock, publish_status
                    FROM pms_product
                    WHERE delete_status = 0
                    ORDER BY id ASC
                    LIMIT %s
                    """,
                    (safe_limit,),
                )
                rows = cur.fetchall() or []
        return [
            {
                "id": int(r["id"]),
                "sku": str(r.get("product_sn") or r["id"]),
                "name": str(r.get("name") or "").strip(),
                "brand_name": str(r.get("brand_name") or ""),
                "category_name": str(r.get("product_category_name") or ""),
                "price_yuan": float(r.get("price") or 0),
                "stock": int(r.get("stock") or 0),
                "publish_status": int(r.get("publish_status") or 0),
            }
            for r in rows
        ]

    def get_product(self, sku_or_id: str) -> MallProductRecord:
        key = (sku_or_id or "").strip()
        if not key:
            raise LookupError("商品编码不能为空")
        with self._connect() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    SELECT id, product_sn, name, brand_name, product_category_name,
                           price, stock, publish_status
                    FROM pms_product
                    WHERE delete_status = 0 AND (product_sn = %s OR CAST(id AS CHAR) = %s)
                    LIMIT 1
                    """,
                    (key, key),
                )
                r = cur.fetchone()
        if r is None:
            raise LookupError(f"未在 mall.pms_product 中找到商品: {sku_or_id}")
        return MallProductRecord(
            id=int(r["id"]),
            product_sn=str(r.get("product_sn") or r["id"]),
            name=str(r.get("name") or "").strip(),
            brand_name=str(r.get("brand_name") or ""),
            category_name=str(r.get("product_category_name") or ""),
            price_yuan=float(r.get("price") or 0),
            stock=int(r.get("stock") or 0),
            publish_status=int(r.get("publish_status") or 0),
        )
