"""
app/core/protocol/clickhouse_healer.py
======================================
[Matt Pocock Deep Module 实践]
专属于 ClickHouse 的 AST 级物理语法与方言自愈引擎。

- Interface: 极简，暴露 heal(sql: str) -> str 与 heal_expression(expr) -> Expression
- Implementation: 内部消化所有 ClickHouse 语法与方言特异性：
  1. MySQL 常用方言函数平滑重写 (DATEDIFF, IFNULL, YEAR, MONTH, DATE_FORMAT, CURDATE, GROUP_CONCAT)
  2. 日期字段 4 位年份字面量自动转 toYear(toDateTime(...))
  3. 聚合别名遮蔽物理列问题 (ClickHouse Code: 184)
  4. 裸中文标识符引号包裹
  5. 单引号不成对容错修复
- Locality: 将 SQL AST 方言治理彻底与业务执行与安全审计解耦，各司其职
"""

from __future__ import annotations
from datetime import datetime, timedelta
import re
from typing import Any, Dict, List, Mapping, Optional
import sqlglot
from sqlglot import exp
from loguru import logger


class ClickHouseDialectHealer:
    """ClickHouse 语法自愈深模块 (Deep Module)"""

    _DATE_FIELDS = frozenset([
        "setl_time", "start_date", "end_date", "fee_ocur_time", "setl_date"
    ])
    _STRICT_DATETIME_FIELDS = frozenset(["start_date", "end_date"])
    _STRING_NUMERIC_FIELDS = frozenset(["ipt_days"])
    _TAB_PADDED_FIELDS = frozenset(["gend"])

    @classmethod
    def heal(cls, sql: str) -> str:
        """
        公共契约接口：修复 SQL 文本中的方言、引号、别名遮蔽与非 ASCII 标识符。
        """
        if not sql:
            return ""

        cand = sql.strip()
        cand = cls._strip_markdown_and_enclosures(cand)

        # 尝试通过 AST 进行方言重写与别名修复
        try:
            parsed = sqlglot.parse_one(cand, read="clickhouse")
            if parsed:
                parsed = cls.heal_expression(parsed)
                cand = parsed.sql(dialect="clickhouse")
            cand = cls._fix_shadowing_aliases(cand)
            cand = cls._quote_non_ascii_identifiers(cand)
            return cand
        except Exception as exc:
            logger.debug(f"[ClickHouseDialectHealer] Initial AST heal fallback: {exc}")

        # 容错修复单引号不成对后再次重试
        cand = cls._repair_unpaired_quotes(cand)
        try:
            parsed = sqlglot.parse_one(cand, read="clickhouse")
            if parsed:
                parsed = cls.heal_expression(parsed)
                cand = parsed.sql(dialect="clickhouse")
            cand = cls._fix_shadowing_aliases(cand)
            cand = cls._quote_non_ascii_identifiers(cand)
        except Exception as exc:
            logger.debug(f"[ClickHouseDialectHealer] Retry AST heal fallback: {exc}")

        return cand

    @classmethod
    def _rewrite_date_year_equalities(cls, expression: exp.Expression) -> None:
        for eq in expression.find_all(exp.EQ):
            left, right = eq.left, eq.right
            if isinstance(left, exp.Column) and left.name.lower() in cls._DATE_FIELDS:
                if isinstance(right, exp.Literal) and right.is_string and re.match(r"^\d{4}$", str(right.this)):
                    try:
                        new_eq = sqlglot.parse_one(
                            f"toYear(toDateTime({left.sql()})) = {right.this}",
                            read="clickhouse",
                        )
                        eq.replace(new_eq)
                    except Exception as exc:
                        logger.debug(f"[ClickHouseDialectHealer] Date year rewrite skipped: {exc}")

    @classmethod
    def _collect_func_args(cls, node: exp.Expression, include_this_first: bool = False) -> List[exp.Expression]:
        if include_this_first:
            args = [node.this] if hasattr(node, "this") and node.this is not None else []
            if hasattr(node, "expressions") and node.expressions:
                args.extend([e for e in node.expressions if e is not None])
            elif hasattr(node, "expression") and node.expression is not None:
                args.append(node.expression)
            return args
        raw = (
            list(node.expressions)
            if hasattr(node, "expressions") and node.expressions
            else [getattr(node, "this", None), getattr(node, "expression", None)]
        )
        return [a for a in raw if a is not None]

    @classmethod
    def _rewrite_binary_dialect_func(cls, node: exp.Expression, func_name: str) -> bool:
        if func_name in ("DATEDIFF", "DATE_DIFF"):
            args = cls._collect_func_args(node)
            if len(args) == 2:
                new_node = exp.Anonymous(
                    this="dateDiff",
                    expressions=[exp.Literal.string("day"), args[1].copy(), args[0].copy()],
                )
                node.replace(new_node)
                logger.debug(f"[AST自愈] 重写 DATEDIFF 为 dateDiff: {new_node.sql(dialect='clickhouse')}")
                return True
        elif func_name in ("IFNULL", "COALESCE", "NVL", "ISNULL"):
            args = cls._collect_func_args(node, include_this_first=isinstance(node, exp.Coalesce))
            if len(args) == 2:
                node.replace(exp.Anonymous(this="ifNull", expressions=[args[0].copy(), args[1].copy()]))
                logger.debug(f"[AST自愈] 重写 {func_name} 为 ifNull")
                return True
            if func_name == "ISNULL" and len(args) == 1:
                node.replace(exp.Anonymous(this="isNull", expressions=[args[0].copy()]))
                logger.debug("[AST自愈] 重写 ISNULL(x) 为 isNull(x)")
                return True
        elif func_name in ("REGEXP_LIKE", "REGEXPLIKE"):
            args = cls._collect_func_args(node)
            if len(args) == 2:
                node.replace(exp.Anonymous(this="match", expressions=[args[0].copy(), args[1].copy()]))
                logger.debug("[AST自愈] 重写 REGEXP_LIKE 为 match")
                return True
        elif func_name in ("STR_TO_DATE", "STRTODATE"):
            args = cls._collect_func_args(node)
            if len(args) >= 1:
                node.replace(exp.Anonymous(this="parseDateTimeBestEffortOrNull", expressions=[args[0].copy()]))
                logger.debug("[AST自愈] 重写 STR_TO_DATE 为 parseDateTimeBestEffortOrNull")
                return True
        elif func_name in ("DATE_FORMAT", "DATEFORMAT"):
            args = cls._collect_func_args(node)
            if len(args) == 2:
                a1, a2 = args[0].sql(dialect="clickhouse"), args[1].sql(dialect="clickhouse")
                node.replace(sqlglot.parse_one(f"formatDateTime({a1}, {a2})", read="clickhouse"))
                logger.debug("[AST自愈] 重写 DATE_FORMAT 为 formatDateTime")
                return True
        return False

    @classmethod
    def _rewrite_unary_dialect_func(cls, node: exp.Expression, func_name: str) -> bool:
        unary_map = {"YEAR": "toYear", "MONTH": "toMonth"}
        if func_name in unary_map:
            arg_node = getattr(node, "this", None) or (
                node.expressions[0] if hasattr(node, "expressions") and node.expressions else None
            )
            if arg_node:
                target = unary_map[func_name]
                node.replace(sqlglot.parse_one(f"{target}({arg_node.sql(dialect='clickhouse')})", read="clickhouse"))
                logger.debug(f"[AST自愈] 重写 {func_name} 为 {target}")
                return True
        if func_name in ("CURDATE", "CURRENTDATE", "CURRENT_DATE"):
            node.replace(sqlglot.parse_one("today()", read="clickhouse"))
            logger.debug("[AST自愈] 重写 CURDATE 为 today()")
            return True
        if func_name in ("GROUP_CONCAT", "GROUPCONCAT"):
            col_node = getattr(node, "this", None) or (
                node.expressions[0] if hasattr(node, "expressions") and node.expressions else None
            )
            sep_node = node.args.get("separator") if hasattr(node, "args") else None
            if not sep_node and hasattr(node, "expressions") and len(node.expressions) > 1:
                sep_node = node.expressions[1]
            sep = sep_node.sql(dialect="clickhouse") if sep_node else "',' "
            if col_node:
                col = col_node.sql(dialect="clickhouse")
                node.replace(sqlglot.parse_one(f"arrayStringConcat(groupUniqArray({col}), {sep})", read="clickhouse"))
                logger.debug("[AST自愈] 重写 GROUP_CONCAT 为 arrayStringConcat")
                return True
        return False

    @classmethod
    def _lookup_historical_max_time(
        cls,
        expression: exp.Expression,
        time_bounds: Optional[Mapping[str, Mapping[str, Any]]] = None,
        reference_now: Optional[datetime] = None,
        stale_days: int = 30,
    ) -> Optional[str]:
        """解析查询涉及的物理表中最新且已滞后于当前墙钟的时间上限 (YYYY-MM-DD HH:MM:SS)。"""
        bounds_map: Dict[str, Mapping[str, Any]] = {}
        if time_bounds is not None:
            bounds_map = {str(k).upper(): v for k, v in time_bounds.items() if isinstance(v, Mapping)}
        else:
            try:
                from app.core.container import ServiceProvider

                mgr = ServiceProvider.try_resolve("schema_manager")
                if mgr is not None and hasattr(mgr, "get_all_time_bounds"):
                    bounds_map = mgr.get_all_time_bounds() or {}
            except Exception as exc:
                logger.debug(f"[ClickHouseDialectHealer] Time bounds lookup skipped: {exc}")
                return None

        if not bounds_map:
            return None

        cte_names = {cte.alias.lower() for cte in expression.find_all(exp.CTE) if cte.alias}
        tables = [
            t.name.upper()
            for t in expression.find_all(exp.Table)
            if t.name and t.name.lower() not in cte_names
        ]
        now_dt = reference_now or datetime.now()
        cutoff = now_dt - timedelta(days=stale_days)

        stale_candidates: List[tuple[datetime, str]] = []
        for tbl in tables:
            info = bounds_map.get(tbl)
            if not info:
                continue
            raw_max = str(info.get("max_time") or "").replace("\t", "").strip()
            if not re.match(r"^\d{4}-\d{2}-\d{2}", raw_max):
                continue
            normalized = raw_max[:19] if len(raw_max) >= 19 else f"{raw_max[:10]} 23:59:59"
            try:
                dt = datetime.strptime(normalized, "%Y-%m-%d %H:%M:%S")
            except ValueError:
                continue
            if dt < cutoff:
                stale_candidates.append((dt, normalized))

        if not stale_candidates:
            return None
        stale_candidates.sort(key=lambda item: item[0], reverse=True)
        return stale_candidates[0][1]

    @classmethod
    def anchor_historical_clock(
        cls,
        expression: exp.Expression,
        time_bounds: Optional[Mapping[str, Mapping[str, Any]]] = None,
        reference_now: Optional[datetime] = None,
        stale_days: int = 30,
    ) -> exp.Expression:
        """将历史陈旧表过滤子句中的 wall-clock now()/today() 确定性锚定到物理表 max_time。"""
        if expression is None:
            return expression

        max_time = cls._lookup_historical_max_time(
            expression, time_bounds=time_bounds, reference_now=reference_now, stale_days=stale_days
        )
        if not max_time:
            return expression

        max_date = max_time[:10]
        filter_roots: List[exp.Expression] = list(expression.find_all(exp.Where)) + list(expression.find_all(exp.Having))
        for sel in expression.find_all(exp.Select):
            prewhere = sel.args.get("prewhere")
            if isinstance(prewhere, exp.Expression):
                filter_roots.append(prewhere)

        rewritten = 0
        for root in filter_roots:
            for node in list(root.walk()):
                if isinstance(node, exp.CurrentTimestamp) or (
                    isinstance(node, (exp.Func, exp.Anonymous))
                    and (getattr(node, "name", "") or getattr(node, "key", "")).lower() == "now"
                ):
                    node.replace(sqlglot.parse_one(f"toDateTime('{max_time}')", read="clickhouse"))
                    rewritten += 1
                elif isinstance(node, exp.CurrentDate) or (
                    isinstance(node, (exp.Func, exp.Anonymous))
                    and (getattr(node, "name", "") or getattr(node, "key", "")).lower() == "today"
                ):
                    node.replace(sqlglot.parse_one(f"toDate('{max_date}')", read="clickhouse"))
                    rewritten += 1

        if rewritten:
            logger.info(
                f"🕒 [ClickHouseDialectHealer] 历史表最大时间 {max_time} 滞后于墙钟，"
                f"已将过滤子句中 {rewritten} 处 now()/today() 锚定至物理上限"
            )
        return expression

    @classmethod
    def _is_any_agg_node(cls, node: exp.Expression) -> bool:
        """识别 ClickHouse any()/anyLast() 聚合节点（排除窗口函数 OVER 上下文）。"""
        if node.find_ancestor(exp.Window) is not None:
            return False
        if isinstance(node, exp.AnyValue):
            return True
        if isinstance(node, (exp.Func, exp.Anonymous)):
            name = (getattr(node, "name", "") or getattr(node, "key", "")).lower()
            return name in ("any", "anylast")
        return False

    @classmethod
    def _has_ungrouped_column_ref(cls, proj: exp.Expression) -> bool:
        """判断投影表达式是否包含不在聚合/窗口函数内的普通列引用。"""
        expr = proj.this if isinstance(proj, exp.Alias) else proj
        for col in expr.find_all(exp.Column):
            if col.find_ancestor(exp.AggFunc, exp.Window) is None and not cls._is_any_agg_node(
                col.parent or col
            ):
                anc = col.parent
                in_any = False
                while anc is not None and anc is not proj:
                    if cls._is_any_agg_node(anc):
                        in_any = True
                        break
                    anc = anc.parent
                if not in_any:
                    return True
        return False

    @classmethod
    def _extract_any_agg_arg(cls, node: exp.Expression) -> Optional[exp.Expression]:
        """提取 any()/anyLast() 的唯一实参表达式（兼容 AnyValue 与 Anonymous/AnonymousAggFunc）。"""
        inner = getattr(node, "this", None)
        if isinstance(inner, exp.Expression):
            return inner
        exprs = getattr(node, "expressions", None) or []
        return exprs[0] if len(exprs) == 1 and isinstance(exprs[0], exp.Expression) else None

    @classmethod
    def unwrap_ungrouped_any(cls, expression: exp.Expression) -> exp.Expression:
        """对无 GROUP BY 且混用普通列的 SELECT，将伪聚合 any(x)/anyLast(x) 剥壳还原为 x。"""
        if expression is None:
            return expression

        unwrapped = 0
        for sel in expression.find_all(exp.Select):
            if sel.args.get("group") is not None:
                continue
            has_plain_col = any(cls._has_ungrouped_column_ref(p) for p in sel.selects)
            if not has_plain_col:
                continue
            for proj in list(sel.selects):
                for node in list(proj.walk()):
                    if cls._is_any_agg_node(node):
                        arg = cls._extract_any_agg_arg(node)
                        if arg is not None:
                            node.replace(arg.copy())
                            unwrapped += 1
        if unwrapped:
            logger.info(f"🔧 [ClickHouseDialectHealer] 已剥离无 GROUP BY 作用域中的 {unwrapped} 处 any()/anyLast() 伪聚合")
        return expression

    @classmethod
    def _heal_datetime_empty_and_trim(
        cls,
        expression: exp.Expression,
        target_fields: Optional[frozenset] = None,
    ) -> None:
        """消除 DateTime 列上的空字符串比较 (Code: 41) 与冗余 trim() 包装。"""
        fields = target_fields or cls._STRICT_DATETIME_FIELDS
        for trim_node in list(expression.find_all(exp.Trim)):
            inner = trim_node.this
            if isinstance(inner, exp.Column) and inner.name.lower() in fields:
                trim_node.replace(inner.copy())

        for cmp_cls, is_neq in ((exp.NEQ, True), (exp.EQ, False)):
            for cmp_node in list(expression.find_all(cmp_cls)):
                left, right = cmp_node.left, cmp_node.right
                col = left if isinstance(left, exp.Column) else (right if isinstance(right, exp.Column) else None)
                lit = right if col is left else left
                if (
                    isinstance(col, exp.Column)
                    and col.name.lower() in fields
                    and isinstance(lit, exp.Literal)
                    and lit.is_string
                    and str(lit.this) == ""
                ):
                    if is_neq:
                        cmp_node.replace(exp.Not(this=exp.Is(this=col.copy(), expression=exp.Null())))
                    else:
                        cmp_node.replace(exp.EQ(this=exp.Literal.number(1), expression=exp.Literal.number(0)))

    @classmethod
    def _heal_string_numeric_columns(cls, expression: exp.Expression) -> None:
        """为直接参与数值聚合或数值比较的 String 数值列（如 ipt_days）补齐 toFloat64OrZero()。"""
        def _wrap_col(col: exp.Column) -> exp.Expression:
            return exp.Anonymous(this="toFloat64OrZero", expressions=[col.copy()])

        for agg_cls in (exp.Avg, exp.Sum):
            for agg_node in list(expression.find_all(agg_cls)):
                inner = agg_node.this
                if isinstance(inner, exp.Column) and inner.name.lower() in cls._STRING_NUMERIC_FIELDS:
                    agg_node.set("this", _wrap_col(inner))

        for cmp_cls in (exp.GT, exp.GTE, exp.LT, exp.LTE):
            for cmp_node in list(expression.find_all(cmp_cls)):
                left, right = cmp_node.left, cmp_node.right
                if (
                    isinstance(left, exp.Column)
                    and left.name.lower() in cls._STRING_NUMERIC_FIELDS
                    and isinstance(right, exp.Literal)
                    and not right.is_string
                ):
                    cmp_node.set("this", _wrap_col(left))
                elif (
                    isinstance(right, exp.Column)
                    and right.name.lower() in cls._STRING_NUMERIC_FIELDS
                    and isinstance(left, exp.Literal)
                    and not left.is_string
                ):
                    cmp_node.set("expression", _wrap_col(right))

    @classmethod
    def _heal_division_by_zero(cls, expression: exp.Expression) -> None:
        """ClickHouse 除以 0 返回 inf/nan 而非 NULL，对非常量分母自动包裹 nullIf(denom, 0)。"""
        for div_node in list(expression.find_all(exp.Div)):
            denom = div_node.expression
            if denom is None:
                continue
            if isinstance(denom, exp.Literal) and not denom.is_string:
                try:
                    if float(str(denom.this)) != 0.0:
                        continue
                except ValueError:
                    pass
            if isinstance(denom, exp.Anonymous) and denom.name.lower() == "nullif":
                continue
            if isinstance(denom, exp.Nullif):
                continue
            div_node.set("expression", exp.Nullif(this=denom.copy(), expression=exp.Literal.number(0)))

    @classmethod
    def _heal_tab_trim_on_coded_columns(cls, expression: exp.Expression) -> None:
        """ClickHouse trim() 不去除尾部 \\t，对已知带制表符枚举列补齐 replaceAll(..., '\\t', '')。"""
        for trim_node in list(expression.find_all(exp.Trim)):
            inner = trim_node.this
            if not (isinstance(inner, exp.Column) and inner.name.lower() in cls._TAB_PADDED_FIELDS):
                continue
            parent = trim_node.parent
            if isinstance(parent, exp.Anonymous) and parent.name.lower() == "replaceall":
                continue
            wrapped = exp.Anonymous(
                this="replaceAll",
                expressions=[trim_node.copy(), exp.Literal.string("\t"), exp.Literal.string("")],
            )
            trim_node.replace(wrapped)

    @classmethod
    def heal_expression(cls, expression: exp.Expression) -> exp.Expression:
        """
        AST 级别自愈：直接对已解析的 sqlglot Expression 进行 ClickHouse 方言转换。
        """
        if expression is None:
            return expression

        cls._rewrite_date_year_equalities(expression)
        cls._heal_datetime_empty_and_trim(expression)
        cls._heal_string_numeric_columns(expression)
        cls._heal_tab_trim_on_coded_columns(expression)
        cls._heal_division_by_zero(expression)
        for node in expression.walk():
            if not isinstance(node, (exp.Func, exp.Anonymous)):
                continue
            func_name = (
                getattr(node, "name", "")
                or getattr(node, "key", "")
                or node.__class__.__name__
            ).upper()
            if not cls._rewrite_binary_dialect_func(node, func_name):
                cls._rewrite_unary_dialect_func(node, func_name)
        cls.unwrap_ungrouped_any(expression)
        cls.anchor_historical_clock(expression)
        return expression

    # ──────────────────────────────────────────────────────────────
    # 内部私有实现 (Private Implementation)
    # ──────────────────────────────────────────────────────────────

    @classmethod
    def _strip_markdown_and_enclosures(cls, sql: str) -> str:
        cand = re.sub(r"^```(?:sql)?\s*", "", sql, flags=re.IGNORECASE).strip()
        cand = re.sub(r"\s*```+$", "", cand).strip()
        cand = cand.rstrip(";； \n\r\t")
        cand = re.split(r"</[^>]+>", cand)[0].strip()
        cand = re.sub(r'["\}\]\s]+$', "", cand).strip().rstrip(";； \n\r\t")
        return cand

    @classmethod
    def _repair_unpaired_quotes(cls, cand: str) -> str:
        if cand.count("'") % 2 == 1:
            if cand.endswith("'"):
                return cand[:-1].strip()
            return cand + "'"
        return cand

    @classmethod
    def _quote_non_ascii_identifiers(cls, sql: str) -> str:
        try:
            parsed = sqlglot.parse_one(sql, read="clickhouse")
            if not parsed:
                return sql
            modified = False
            for alias_node in parsed.find_all(exp.Alias):
                raw_alias = alias_node.alias or ""
                needs_quote = any(ord(c) > 127 for c in raw_alias) or not raw_alias.isidentifier()
                current_ident = alias_node.args.get("alias")
                is_already_quoted = getattr(current_ident, "quoted", False)
                if needs_quote and not is_already_quoted:
                    alias_node.set("alias", exp.to_identifier(raw_alias, quoted=True))
                    modified = True
            return parsed.sql(dialect="clickhouse") if modified else sql
        except Exception:
            return sql

    @classmethod
    def _fix_shadowing_aliases(cls, sql: str) -> str:
        """修复 ClickHouse 聚合别名遮蔽物理列问题 (Code: 184)"""
        try:
            parsed = sqlglot.parse_one(sql, read="clickhouse")
            if not parsed:
                return sql

            modified = False
            for select_node in parsed.find_all(exp.Select):
                where_node = select_node.args.get("where")
                prewhere_node = select_node.args.get("prewhere")
                group_node = select_node.args.get("group")
                if not where_node and not prewhere_node and not group_node:
                    continue

                from_node = select_node.args.get("from_") or select_node.args.get("from")
                table_target = None
                if from_node:
                    tbl = from_node.find(exp.Table)
                    if tbl:
                        table_target = tbl.alias or tbl.name

                filter_cols = set()
                for fn in (where_node, prewhere_node):
                    if fn:
                        for col in fn.find_all(exp.Column):
                            filter_cols.add(col.name.lower())

                group_expr_cols = set()
                if group_node:
                    for g_expr in group_node.expressions or []:
                        if not isinstance(g_expr, exp.Column):
                            for col in g_expr.find_all(exp.Column):
                                group_expr_cols.add(col.name.lower())

                active_cols = filter_cols | group_expr_cols

                shadow_cols_to_qualify = set()
                for expr in select_node.selects:
                    if isinstance(expr, exp.Alias):
                        raw_alias = expr.alias
                        alias_name = raw_alias.lower()
                        has_agg = bool(list(expr.find_all(exp.AggFunc)))
                        is_literal = isinstance(expr.this, exp.Literal)
                        is_not_plain_col = not (
                            isinstance(expr.this, exp.Column) and expr.this.name.lower() == alias_name
                        )

                        target_alias = raw_alias
                        if filter_cols and has_agg and (alias_name in filter_cols):
                            agg_node = next(expr.find_all(exp.AggFunc))
                            func_name = agg_node.key.lower() if hasattr(agg_node, "key") else "agg"
                            target_alias = f"{func_name}_{raw_alias}"
                            expr.set("alias", exp.to_identifier(target_alias))
                            modified = True
                        elif active_cols and (alias_name in active_cols) and (is_literal or is_not_plain_col):
                            if table_target:
                                shadow_cols_to_qualify.add(alias_name)
                            else:
                                target_alias = f"target_{raw_alias}"
                                expr.set("alias", exp.to_identifier(target_alias))
                                modified = True

                if shadow_cols_to_qualify and table_target:
                    for fn in (where_node, prewhere_node):
                        if fn:
                            for col in fn.find_all(exp.Column):
                                if col.name.lower() in shadow_cols_to_qualify and not col.table:
                                    col.set("table", exp.to_identifier(table_target))
                                    modified = True
                    if group_node:
                        for g_expr in group_node.expressions or []:
                            if not isinstance(g_expr, exp.Column):
                                for col in g_expr.find_all(exp.Column):
                                    if col.name.lower() in shadow_cols_to_qualify and not col.table:
                                        col.set("table", exp.to_identifier(table_target))
                                        modified = True
                        for expr in select_node.selects:
                            target_expr = expr.this if isinstance(expr, exp.Alias) else expr
                            if not isinstance(target_expr, exp.Column):
                                for col in target_expr.find_all(exp.Column):
                                    if col.name.lower() in shadow_cols_to_qualify and not col.table:
                                        col.set("table", exp.to_identifier(table_target))
                                        modified = True

            return parsed.sql(dialect="clickhouse") if modified else sql
        except Exception:
            return sql
