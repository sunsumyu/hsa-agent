"""
app/core/tool_engine/grounder.py
================================
[V200.0] 确定性 AST 模式地面化接缝 (AST Schema Grounder)。
基于 sqlglot 在执行接缝前统一重写逻辑别名、中文表名和数据仓库别名至物理数据库真实表。
表名与字段别名映射完全由当前激活域的 ``schema_registry`` 提供（零域启动时为空映射）。
"""

from __future__ import annotations

import re
from typing import Dict, List, Set, Tuple

import sqlglot
from loguru import logger
from sqlglot import exp

from app.core.registry.schema_registry import schema_registry


class SchemaGrounder:
    """确定性模式地面化器 (Deterministic Schema Grounder)。"""

    @classmethod
    def get_table_aliases(cls) -> Dict[str, str]:
        return schema_registry.get_table_aliases()

    @classmethod
    def get_column_aliases(cls) -> Dict[str, str]:
        return schema_registry.get_column_aliases()

    @classmethod
    def ground_sql(cls, raw_sql: str) -> Tuple[str, List[str], List[str]]:
        """对 SQL 进行 AST 级模式地面化重写。"""
        if not raw_sql:
            return "", [], []

        clean = raw_sql.strip().rstrip(";； \n\r\t")
        table_aliases = cls.get_table_aliases()
        column_aliases = cls.get_column_aliases()

        for k, v in table_aliases.items():
            if re.search(r"[\u4e00-\u9fa5]", str(k)) and str(k) in clean:
                clean = clean.replace(str(k), v)
        for k, v in column_aliases.items():
            k_str = str(k)
            if re.search(r"[\u4e00-\u9fa5]", k_str):
                if k_str in clean:
                    clean = clean.replace(k_str, v)
            else:
                clean = re.sub(r"\b" + re.escape(k_str) + r"\b", v, clean, flags=re.IGNORECASE)

        try:
            tree = sqlglot.parse_one(clean, read="clickhouse")
        except Exception:
            return clean, [], []

        rewritten_count = 0
        used_tables: List[str] = []
        hints: List[str] = []

        cte_aliases: Set[str] = {
            cte.alias.lower()
            for cte in tree.find_all(exp.CTE)
            if cte.alias
        }

        lower_table_aliases = {str(k).lower(): v for k, v in table_aliases.items()}
        for table_node in tree.find_all(exp.Table):
            t_name = table_node.name.lower()
            if t_name in cte_aliases or t_name in {"dual"}:
                continue

            if t_name in lower_table_aliases:
                target_real_table = lower_table_aliases[t_name]
                logger.info(f"🔄 [SchemaGrounder] AST 表名地面化映射: `{table_node.name}` -> `{target_real_table}`")
                table_node.set("this", exp.to_identifier(target_real_table))
                used_tables.append(target_real_table)
                rewritten_count += 1
            else:
                used_tables.append(t_name)

        rewritten_sql = tree.sql(dialect="clickhouse")
        if rewritten_count > 0:
            hints.append(f"已自动将逻辑表名重写为底层物理表 (影响 {rewritten_count} 处)")

        return rewritten_sql, used_tables, hints

    @classmethod
    def get_registered_tables_hint(cls) -> str:
        """获取所有可用物理表清单，供反思智能体提供强提示。"""
        all_tables = schema_registry.get_all_table_names()
        return f"系统当前可用底层物理主表清单: {all_tables}"
