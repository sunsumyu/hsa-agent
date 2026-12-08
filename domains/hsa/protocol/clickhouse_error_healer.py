"""
app/core/protocol/clickhouse_error_healer.py
============================================
[Deep Module] ClickHouse 运行期异常分类与自动自愈执行引擎

遵循 Matt Pocock 的 Deep Module 设计原则 (Narrow Interface, Deep Implementation):
- 窄接口:
    - heal_clickhouse_execution_error(sql: str, err_msg: str) -> Optional[str]
    - execute_with_auto_heal(query_func, initial_sql: str) -> Tuple[Any, str]
    - heal_group_by_215(sql_text: str, err_str: str) -> str
    - heal_timestamp_tab(sql_text: str) -> str
- 深实现:
    - 消化 Code: 6 (CANNOT_PARSE_TEXT，时间戳制表符污染) 正则清洗
    - 消化 Code: 215 (not under aggregate function) 全限定列名提取与 GROUP BY 动态补齐
    - 消化 Code: 184 (ILLEGAL_AGGREGATION / 聚合别名遮蔽物理列) AST 级重命名与限定
    - 封装通用异步重试执行闭环，消除业务调用方散落的 try-catch 重试样板代码
"""

from __future__ import annotations
import inspect
import re
from typing import Any, Callable, Optional, Tuple, TypeVar, Awaitable
from loguru import logger

T = TypeVar("T")


def heal_timestamp_tab(sql_text: str) -> str:
    """
    [Code: 6] 时间戳解析自愈器：
    1. fqz_fymx_test 的 setl_time 是 String 类型且尾部带 \\t，
       裸 toDateTime(col) 会报 CANNOT_PARSE_TEXT。
       自动将 toDateTime(col) 替换为 toDateTime(substring(trim(col),1,19))。
    2. 清洗形如 '2024-01-01\\t12:00:00' 中的 \\t 制表符。
    """
    if not sql_text:
        return ""

    cand = sql_text

    # 1. 自动注入 substring(trim(col), 1, 19) 清洗包装
    pattern = r'toDateTime\(\s*((?!substring|trim\s*\()[A-Za-z_][\w.]*)\s*\)'
    cand = re.sub(
        pattern,
        lambda m: f'toDateTime(substring(trim({m.group(1)}),1,19))',
        cand,
        flags=re.IGNORECASE
    )

    # 2. 替换日期时间字符串字面量中夹带的制表符为单个空格
    if "\t" in cand:
        cand = re.sub(
            r"('(?:\d{4}-\d{2}-\d{2})?)\t((?:\d{2}:\d{2}:\d{2})?')",
            r"\1 \2",
            cand
        )
        cand = re.sub(r"(toDateTime\s*\([^)]*)\t([^)]*\))", r"\1 \2", cand)
        cand = cand.replace("\t", " ")

    if cand != sql_text:
        logger.info("🔧 [ClickHouseHealer] Code: 6 时间戳已修复")
    return cand


def _append_group_by_col_ast(select_node: Any, bad_col: str) -> bool:
    """仅当 Select 节点已有 GROUP BY 且未包含 bad_col 时，安全追加分组列。"""
    import sqlglot
    from sqlglot import exp

    group_node = select_node.args.get("group")
    if group_node is None:
        return False
    existing_cols = {
        c.name.lower()
        for g in (group_node.expressions or [])
        for c in g.find_all(exp.Column)
    }
    if bad_col.lower() in existing_cols:
        return False
    select_node.group_by(sqlglot.parse_one(bad_col, read="clickhouse"), append=True, copy=False)
    return True


def heal_group_by_215(sql_text: str, err_str: str) -> str:
    """
    [Code: 215] 聚合缺失列自愈器（AST 作用域感知，严禁跨 CTE 误追加）：
    从 ClickHouse 报错信息中提取未聚合字段及所在查询作用域，仅在匹配的 GROUP BY 子句中补齐。
    """
    match = re.search(
        r"Column\s+'(?:[^']+\.)*([^']+)'\s+is\s+not\s+under\s+aggregate",
        err_str,
        re.IGNORECASE
    )
    if not match:
        return sql_text

    bad_col = match.group(1).strip()
    query_match = re.search(r"In\s+query\s+([A-Za-z_]\w*)", err_str, re.IGNORECASE)
    target_cte = query_match.group(1).strip().lower() if query_match else None

    try:
        import sqlglot
        from sqlglot import exp

        tree = sqlglot.parse_one(sql_text, read="clickhouse")
        if target_cte:
            for cte in tree.find_all(exp.CTE):
                if (cte.alias_or_name or "").lower() == target_cte:
                    inner_sel = cte.this if isinstance(cte.this, exp.Select) else None
                    if inner_sel is not None and _append_group_by_col_ast(inner_sel, bad_col):
                        logger.warning(f"🔧 [ClickHouseHealer] 在 CTE `{target_cte}` 补齐未分组字段: `{bad_col}`")
                        return tree.sql(dialect="clickhouse")
                    return sql_text

        for sel in tree.find_all(exp.Select):
            if sel.args.get("group") is None:
                continue
            proj_cols = {c.name.lower() for expr in (sel.expressions or []) for c in expr.find_all(exp.Column)}
            if bad_col.lower() in proj_cols and _append_group_by_col_ast(sel, bad_col):
                logger.warning(f"🔧 [ClickHouseHealer] 识别到未分组字段: `{bad_col}`，执行 AST 追加修复...")
                return tree.sql(dialect="clickhouse")
    except Exception as exc:
        logger.debug(f"[ClickHouseHealer] AST group_by 215 heal skipped: {exc}")
    return sql_text


def heal_date_conversion_on_datetime_43(sql_text: str, err_str: str) -> str:
    """
    [Code: 43] DateTime 列误套 String 解析函数自愈器：
    当 ClickHouse 报错 `Illegal type DateTime of first argument of function toDateOrNull` 等时，
    用 sqlglot AST 自动剥离冗余外层转换函数（如 toDateOrNull(start_date) -> start_date）。
    """
    fn_match = re.search(
        r"Illegal\s+type\s+DateTime\s+of\s+first\s+argument\s+of\s+function\s+(\w+)",
        err_str,
        re.IGNORECASE,
    )
    if not fn_match:
        return sql_text
    bad_fn = fn_match.group(1).strip().lower()
    try:
        import sqlglot
        from sqlglot import exp

        tree = sqlglot.parse_one(sql_text, read="clickhouse")
        changed = False

        def _unwrap(node: exp.Expression) -> exp.Expression:
            nonlocal changed
            if isinstance(node, exp.Anonymous) and node.name.lower() == bad_fn and len(node.expressions) == 1:
                changed = True
                return node.expressions[0]
            if isinstance(node, exp.Func) and node.sql_name().lower() == bad_fn and node.this is not None:
                changed = True
                return node.this
            return node

        tree = tree.transform(_unwrap)
        if changed:
            logger.warning(f"🔧 [ClickHouseHealer] Code: 43 剥离 DateTime 列上的冗余转换 `{bad_fn}(...)`")
            return tree.sql(dialect="clickhouse")
    except Exception as exc:
        logger.debug(f"[ClickHouseHealer] AST Code 43 heal skipped: {exc}")
    return sql_text


def heal_join_type_mismatch_53(sql_text: str) -> str:
    """
    [Code: 53] JOIN ON 关联键类型不匹配自愈器：
    当 ClickHouse 报 `TYPE_MISMATCH`（如 String 与 Int64/UInt64 直接 JOIN）时，
    将 JOIN ON 等式两侧的裸列统一包裹为 `toString(...)`。
    """
    try:
        import sqlglot
        from sqlglot import exp

        tree = sqlglot.parse_one(sql_text, read="clickhouse")
        changed = False
        for join_node in tree.find_all(exp.Join):
            on_expr = join_node.args.get("on")
            if on_expr is None:
                continue
            for eq_node in list(on_expr.find_all(exp.EQ)):
                left, right = eq_node.left, eq_node.right
                if isinstance(left, exp.Column) and isinstance(right, exp.Column):
                    eq_node.set("this", exp.Anonymous(this="toString", expressions=[left.copy()]))
                    eq_node.set("expression", exp.Anonymous(this="toString", expressions=[right.copy()]))
                    changed = True
        if changed:
            logger.warning("🔧 [ClickHouseHealer] Code: 53 已为 JOIN ON 关联键补齐 toString() 类型对齐")
            return tree.sql(dialect="clickhouse")
    except Exception as exc:
        logger.debug(f"[ClickHouseHealer] AST Code 53 heal skipped: {exc}")
    return sql_text


def heal_string_date_func_43(sql_text: str, err_str: str) -> str:
    """
    [Code: 43] String 日期列直接传入日期函数自愈器：
    当 ClickHouse 报错 `Illegal type String of ... argument of function formatDateTime/toYYYYMM/toYear...` 时，
    自动将裸列参数包裹为 `toDateTime(substring(trim(col), 1, 19))`。
    """
    fn_match = re.search(
        r"Illegal\s+type\s+String\s+of\s+(?:first\s+)?argument\s+of\s+function\s+(\w+)",
        err_str,
        re.IGNORECASE,
    )
    if not fn_match:
        return sql_text
    bad_fn = fn_match.group(1).strip().lower()
    if bad_fn not in {"formatdatetime", "toyyyymm", "toyyyymmdd", "toyear", "tomonth", "todate"}:
        return sql_text
    try:
        import sqlglot
        from sqlglot import exp

        tree = sqlglot.parse_one(sql_text, read="clickhouse")
        changed = False

        def _wrap_str_date(node: exp.Expression) -> exp.Expression:
            nonlocal changed
            is_match = (
                (isinstance(node, exp.Anonymous) and node.name.lower() == bad_fn and node.expressions)
                or (bad_fn == "formatdatetime" and isinstance(node, exp.TimeToStr) and node.this is not None)
                or (isinstance(node, exp.Func) and node.sql_name().lower() == bad_fn and node.this is not None)
            )
            if not is_match:
                return node
            target = node.expressions[0] if isinstance(node, exp.Anonymous) else node.this
            if isinstance(target, exp.Column):
                wrapped = sqlglot.parse_one(
                    f"toDateTime(substring(trim({target.sql(dialect='clickhouse')}), 1, 19))",
                    read="clickhouse",
                )
                if isinstance(node, exp.Anonymous):
                    node.expressions[0] = wrapped
                else:
                    node.set("this", wrapped)
                changed = True
            return node

        tree = tree.transform(_wrap_str_date)
        if changed:
            logger.warning(f"🔧 [ClickHouseHealer] Code: 43 为 `{bad_fn}` 内的 String 日期列补齐 toDateTime(substring(trim(...)))")
            return tree.sql(dialect="clickhouse")
    except Exception as exc:
        logger.debug(f"[ClickHouseHealer] AST String-date Code 43 heal skipped: {exc}")
    return sql_text


def heal_datetime_empty_41(sql_text: str) -> str:
    """
    [Code: 41] DateTime 字段与空字符串 '' 比较或冗余 trim() 自愈器：
    当 ClickHouse 报 CANNOT_PARSE_DATETIME（如 Cannot read DateTime: while converting ''）时，
    剥离所有日期时间列上的 <> '' / = '' / trim()。
    """
    try:
        import sqlglot
        from domains.hsa.protocol.clickhouse_healer import ClickHouseDialectHealer

        tree = sqlglot.parse_one(sql_text, read="clickhouse")
        ClickHouseDialectHealer._heal_datetime_empty_and_trim(
            tree,
            target_fields=ClickHouseDialectHealer._DATE_FIELDS,
        )
        healed = tree.sql(dialect="clickhouse")
        if healed != sql_text:
            logger.warning("🔧 [ClickHouseHealer] Code: 41 已清理 DateTime 列上的空字符串比较/trim()")
        return healed
    except Exception as exc:
        logger.debug(f"[ClickHouseHealer] AST Code 41 heal skipped: {exc}")
        return sql_text


def heal_shadowing_alias_184(sql_text: str) -> str:
    """
    [Code: 184] 别名遮蔽物理列自愈器：
    当 WHERE 或 HAVING 中的过滤字段与 SELECT 别名同名时，解除遮蔽。
    """
    from domains.hsa.protocol.clickhouse_healer import ClickHouseDialectHealer
    return ClickHouseDialectHealer._fix_shadowing_aliases(sql_text)


def heal_clickhouse_execution_error(sql: str, err_msg: str) -> Optional[str]:
    """
    根据运行期 ClickHouse 错误特征，匹配最佳修复策略。
    若生成有效的新 SQL（且与原 SQL 不同），返回修复后的 SQL；否则返回 None。
    """
    if not sql or not err_msg:
        return None

    err_str = str(err_msg)

    # 1. Code 6: 时间戳解析错误
    if "Code: 6" in err_str or "CANNOT_PARSE_TEXT" in err_str or "\\t" in err_str or "\t" in sql:
        healed = heal_timestamp_tab(sql)
        if healed != sql:
            return healed

    # 2. Code 215: GROUP BY 缺失列（先解除别名遮蔽/无 GROUP BY 的 any 伪聚合，再补齐 GROUP BY）
    if "Code: 215" in err_str or "not under aggregate" in err_str:
        healed_alias = heal_shadowing_alias_184(sql)
        if healed_alias != sql:
            return healed_alias
        try:
            import sqlglot
            from domains.hsa.protocol.clickhouse_healer import ClickHouseDialectHealer

            tree = sqlglot.parse_one(sql, read="clickhouse")
            unwrapped = ClickHouseDialectHealer.unwrap_ungrouped_any(tree).sql(dialect="clickhouse")
            if unwrapped != sql:
                return unwrapped
        except Exception as exc:
            logger.debug(f"[ClickHouseHealer] AST unwrap_ungrouped_any skipped: {exc}")
        healed = heal_group_by_215(sql, err_str)
        if healed != sql:
            return healed

    # 3. Code 184: 别名遮蔽物理列或非法聚合
    if (
        "Code: 184" in err_str
        or "ILLEGAL_AGGREGATION" in err_str
        or "is found in WHERE in query" in err_str
    ):
        healed = heal_shadowing_alias_184(sql)
        if healed != sql:
            return healed

    # 4. Code 41: DateTime 列与空字符串比较或无法解析
    if "Code: 41" in err_str or "CANNOT_PARSE_DATETIME" in err_str or "Cannot read DateTime" in err_str:
        healed = heal_datetime_empty_41(sql)
        if healed != sql:
            return healed

    # 5. Code 43 / Code 386: DateTime 列误套字符串函数，或 String 数值列类型不兼容
    if (
        "Code: 43" in err_str
        or "ILLEGAL_TYPE_OF_ARGUMENT" in err_str
        or "Code: 386" in err_str
        or "NO_COMMON_TYPE" in err_str
    ):
        healed = heal_date_conversion_on_datetime_43(sql, err_str)
        if healed != sql:
            return healed
        healed_str_date = heal_string_date_func_43(sql, err_str)
        if healed_str_date != sql:
            return healed_str_date
        try:
            import sqlglot
            from domains.hsa.protocol.clickhouse_healer import ClickHouseDialectHealer

            tree = sqlglot.parse_one(sql, read="clickhouse")
            ClickHouseDialectHealer._heal_string_numeric_columns(tree)
            healed_num = tree.sql(dialect="clickhouse")
            if healed_num != sql:
                return healed_num
        except Exception as exc:
            logger.debug(f"[ClickHouseHealer] AST Code 43/386 heal skipped: {exc}")

    # 6. Code 53: JOIN ON 关联键类型不匹配 (TYPE_MISMATCH)
    if "Code: 53" in err_str or "TYPE_MISMATCH" in err_str:
        healed_join = heal_join_type_mismatch_53(sql)
        if healed_join != sql:
            return healed_join

    return None


async def execute_with_auto_heal(
    query_func: Callable[[str], Awaitable[T] | T],
    initial_sql: str
) -> Tuple[T, str]:
    """
    [高阶执行闭环] 封装【执行 -> 捕获 ClickHouse 异常 -> 自愈重写 -> 重试】完整生命周期。
    
    Args:
        query_func: 异步或同步查询函数，接收 SQL 字符串作为参数
        initial_sql: 待执行的原始或已净化 SQL
        
    Returns:
        Tuple[T, str]: (查询结果数据, 最终成功执行的 SQL)
        
    Raises:
        Exception: 若初次报错且无法自愈，或重试后仍报错，向上抛出最终异常
    """
    safe_sql = initial_sql
    try:
        res = query_func(safe_sql)
        records = await res if inspect.isawaitable(res) else res
        return records, safe_sql
    except Exception as first_err:
        err_str = str(first_err)
        healed_sql = heal_clickhouse_execution_error(safe_sql, err_str)

        if not healed_sql or healed_sql == safe_sql:
            # 无法自愈，直接抛出原始异常
            raise first_err

        logger.info(f"🔄 [ClickHouseHealer] 捕获执行异常，自动应用修复重试: {err_str[:120]}")
        try:
            res_retry = query_func(healed_sql)
            records = await res_retry if inspect.isawaitable(res_retry) else res_retry
            logger.info("✅ [ClickHouseHealer] 自愈重试成功执行通过！")
            return records, healed_sql
        except Exception as retry_err:
            logger.error(f"❌ [ClickHouseHealer] 自愈重试后仍失败: {retry_err}")
            raise retry_err
