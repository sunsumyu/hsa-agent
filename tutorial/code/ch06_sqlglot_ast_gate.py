"""
源码精读第 6 章配套实验：用 sqlglot AST 检查 SQL
===================================================================
对应真实源码：app/skills/security/security.py (SQLGuardian)
运行方式：python tutorial/code/ch06_sqlglot_ast_gate.py（仅依赖 sqlglot，不需要数据库）
"""

from __future__ import annotations
from typing import Dict, Set
import sqlglot
from sqlglot import exp

VALID_PREFIXES = ("fqz_",)
FORBIDDEN_TABLES = {"users", "orders", "patient_info", "medical_fees"}
FORBIDDEN_NODES = (exp.Drop, exp.Delete, exp.Update, exp.Insert, exp.Alter, exp.Create)


class SecurityViolationError(Exception):
    pass


def mini_sql_guardian(sql: str, tenant_id: str = "520200") -> str:
    """5 步 SQL 检查：解析 AST -> 拦截写操作 -> 表名白名单 -> 恒假矛盾拦截 -> 注入租户条件。"""
    # 1. 解析 ClickHouse AST
    try:
        tree = sqlglot.parse_one(sql, read="clickhouse")
    except Exception as exc:
        raise SecurityViolationError(f"SQL 语法解析失败: {exc}") from exc

    # 2. 拦截任何 DDL / DML 写操作节点
    for node_type in FORBIDDEN_NODES:
        if tree.find(node_type) is not None:
            raise SecurityViolationError(f"禁止执行非只读操作: {node_type.__name__}")

    # 3. 表名白名单与不在白名单中的表名拦截
    for table in tree.find_all(exp.Table):
        tname = table.name.lower()
        if tname in FORBIDDEN_TABLES or not tname.startswith(VALID_PREFIXES):
            raise SecurityViolationError(f"不在白名单中的表名被拦截: {table.name}")

    # 4. 恒假互斥谓词拦截（检测同一列在同一 AND 条件下被要求等于两个不同字面量）
    where = tree.find(exp.Where)
    if where is not None:
        eq_values: Dict[str, Set[str]] = {}
        for eq in where.find_all(exp.EQ):
            if isinstance(eq.left, exp.Column) and isinstance(eq.right, exp.Literal):
                col = eq.left.name.lower()
                val = eq.right.this
                eq_values.setdefault(col, set()).add(val)
                if len(eq_values[col]) > 1:
                    raise SecurityViolationError(
                        f"检测到恒假互斥谓词: 字段 `{col}` 同时等于多个互斥值 {sorted(eq_values[col])}"
                    )

    # 5. AST 级强制注入统筹区租户隔离条件（aaa027）
    if isinstance(tree, exp.Select):
        tenant_cond = exp.EQ(
            this=exp.column("aaa027"),
            expression=exp.Literal.string(tenant_id),
        )
        tree = tree.where(tenant_cond)

    return tree.sql(dialect="clickhouse")


def demo() -> None:
    cases = [
        ("合法查询 + 自动注入租户隔离", "SELECT psn_name, det_item_fee_sumamt FROM fqz_fymx_test WHERE gend = '1'", True),
        ("拦截越权写操作 (DROP)", "DROP TABLE fqz_fymx_test", False),
        ("拦截不在白名单中的虚构表名 (patient_info)", "SELECT * FROM patient_info WHERE gend = '1'", False),
        ("拦截恒假互斥谓词", "SELECT * FROM fqz_fymx_test WHERE hilist_name = '益母草颗粒' AND hilist_name = '阿莫西林'", False),
    ]

    for title, raw_sql, expect_pass in cases:
        try:
            safe_sql = mini_sql_guardian(raw_sql, tenant_id="520200")
            print(f"[PASS] {title}\n       -> 改写后 SQL: {safe_sql}")
            assert expect_pass, f"预期应拦截但放行了: {title}"
            assert "aaa027 = '520200'" in safe_sql
        except SecurityViolationError as err:
            print(f"[BLOCK] {title}\n        -> 拦截原因: {err}")
            assert not expect_pass, f"预期应放行但被拦截了: {title}"

    print("\n第 6 章 sqlglot AST 检查实验全部通过。")


if __name__ == "__main__":
    demo()
