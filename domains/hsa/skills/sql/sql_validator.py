"""
domains/hsa/skills/sql/sql_validator.py
=======================================
[V150.0 / Matt Pocock Deep Module] AST 级 SQL 逻辑等价性校验与静态治理规则链深模块

合并职责：
1. ``check_sql_semantic_equivalence``：AST 归一化 + sqlglot optimizer 语义等价性比对
2. ``validate_pk_group_by`` / ``validate_dynamic_governance`` / ``validate_join_cartesian`` / ``run_sql_linter_pipeline``
3. ``SQLLogicValidator`` 与 ``sql_validator`` (LazyProxy 单例)
"""

from __future__ import annotations

import os
import re
from typing import Any, Dict, Optional, Tuple

import yaml
from loguru import logger
from sqlglot import exp, parse_one
from sqlglot.optimizer import optimize

from app.core.container import LazyProxy


def check_sql_semantic_equivalence(
    sql1: str,
    sql2: str,
    dialect: str = "clickhouse",
) -> Tuple[bool, str]:
    """深度逻辑对比：通过 AST 树判断两个 SQL 是否在语义上等价。"""
    try:
        tree1 = parse_one(sql1, read=dialect).transform(
            lambda node: node.copy()
            if not isinstance(node, exp.Identifier)
            else exp.Identifier(this=node.this.lower(), quoted=node.args.get("quoted"))
        )
        tree2 = parse_one(sql2, read=dialect).transform(
            lambda node: node.copy()
            if not isinstance(node, exp.Identifier)
            else exp.Identifier(this=node.this.lower(), quoted=node.args.get("quoted"))
        )

        tree1 = optimize(tree1)
        tree2 = optimize(tree2)

        norm_sql1 = tree1.sql(dialect=dialect, normalize_functions=True, pad=0, pretty=False)
        norm_sql2 = tree2.sql(dialect=dialect, normalize_functions=True, pad=0, pretty=False)

        if norm_sql1 == norm_sql2:
            return True, "语义完全等价 (AST 归一化后匹配)"

        return False, "逻辑不一致 (发现实质性差异)"
    except Exception as exc:
        logger.error(f"SQL AST 解析失败: {exc}")
        return False, f"解析异常: {str(exc)}"


def load_governance_config(config_path: str = "domains/hsa/configs/audit_governance.yaml") -> Dict[str, Any]:
    """加载通用审计治理红线配置。"""
    if os.path.exists(config_path):
        try:
            with open(config_path, "r", encoding="utf-8") as f:
                return yaml.safe_load(f) or {}
        except Exception as exc:
            logger.warning(f"[SQLLinter] 审计治理配置加载失败: {exc}")
    return {}


def validate_pk_group_by(sql: str) -> Tuple[bool, str]:
    """基础架构校验：主键聚合拦截（禁止按系统底层单行流水物理 ID，如 MSG_ID, REC_ID 分组）。"""
    sql_upper = str(sql or "").upper()
    if "GROUP BY" in sql_upper and any(agg in sql_upper for agg in ["COUNT", "SUM", "AVG"]):
        forbidden_pks = ["MSG_ID", "REC_ID"]
        gb_clause = sql_upper.split("GROUP BY")[-1]
        for delim in ["ORDER BY", "HAVING", "LIMIT", "WINDOW", "SETTINGS", ";"]:
            if delim in gb_clause:
                gb_clause = gb_clause.split(delim)[0]
        for pk in forbidden_pks:
            if re.search(rf"\b{pk}\b", gb_clause):
                return False, f"❌ [架构拦截] 聚合查询禁止按唯一流水记录 ID `{pk}` 分组。"
    return True, ""


def validate_dynamic_governance(sql: str, config: Optional[Dict[str, Any]] = None) -> Tuple[bool, str]:
    """动态业务规则拦截（从治理配置加载，包含模糊匹配红线与时间维度准确性校验）。"""
    sql_upper = str(sql or "").upper()
    cfg = config if config is not None else load_governance_config()
    rules = cfg.get("interception_rules", [])

    for rule in rules:
        rule_id = rule.get("id")
        if rule_id == "no_fuzzy_matching":
            keywords = rule.get("keywords", [])
            if "LIKE" in sql_upper and any(kw.upper() in sql_upper for kw in keywords):
                return False, f"❌ [治理拦截] {rule.get('name')}: {rule.get('description')}"

        if rule_id == "temporal_dimension_check":
            triggers = rule.get("trigger_keywords", [])
            if any(kw.upper() in sql_upper for kw in triggers):
                forbidden = rule.get("forbidden_fields", [])
                mandatory = rule.get("mandatory_fields", [])
                if any(f.upper() in sql_upper for f in forbidden) and not any(m.upper() in sql_upper for m in mandatory):
                    return False, f"❌ [维度拦截] {rule.get('name')}: {rule.get('description')}"

    return True, ""


def validate_join_cartesian(sql: str) -> Tuple[bool, str]:
    """通用安全校验：AST 级 JOIN 关联条件与笛卡尔积校验。"""
    sql_upper = str(sql or "").upper()
    try:
        parsed = parse_one(sql, read="clickhouse")
        if parsed:
            for j in parsed.find_all(exp.Join):
                is_cross = (getattr(j, "kind", "") or "").upper() == "CROSS"
                has_condition = bool(j.args.get("on") or j.args.get("using"))
                if not is_cross and not has_condition:
                    return False, "❌ [安全拦截] JOIN 语句缺失关联条件，禁止执行潜在的笛卡尔积查询。"
                if is_cross and not has_condition:
                    select_parent = j.find_ancestor(exp.Select)
                    has_where = bool(select_parent and select_parent.args.get("where"))
                    if not has_where:
                        return False, "❌ [安全拦截] CROSS JOIN 语句缺失 WHERE 关联过滤条件，禁止执行无界笛卡尔积查询。"
    except Exception:
        if "JOIN" in sql_upper and "CROSS JOIN" not in sql_upper and " ON " not in sql_upper and " USING " not in sql_upper:
            return False, "❌ [安全拦截] JOIN 语句缺失关联条件，禁止执行潜在的笛卡尔积查询。"

    return True, ""


_ENTITY_NAME_COLUMNS = frozenset({
    "fixmedins_name",
    "medins_name",
    "org_name",
    "hosp_name",
    "drug_name",
})


def _unwrap_like_column(node: Any) -> Optional[str]:
    """Normalize LIKE target column by unwrapping TRIM/LOWER/UPPER wrappers."""
    cur = node
    while isinstance(cur, (exp.Trim, exp.Lower, exp.Upper)):
        cur = cur.this
    if isinstance(cur, exp.Column) and cur.name:
        return cur.name.lower()
    return None


def _flatten_and_terms(node: Any) -> list[Any]:
    if isinstance(node, exp.And):
        return _flatten_and_terms(node.this) + _flatten_and_terms(node.expression)
    return [node]


def validate_no_split_entity_like(sql: str) -> Tuple[bool, str]:
    """AST 级语义防线：禁止将单一机构/药品名称拆成同列多条 AND LIKE 条件。"""
    try:
        parsed = parse_one(sql, read="clickhouse")
    except Exception:
        return True, ""
    if not parsed:
        return True, ""

    for where in parsed.find_all(exp.Where):
        col_patterns: Dict[str, list[str]] = {}
        for term in _flatten_and_terms(where.this):
            if not isinstance(term, exp.Like):
                continue
            col_name = _unwrap_like_column(term.this)
            if not col_name or col_name not in _ENTITY_NAME_COLUMNS:
                continue
            pat_node = term.expression
            if isinstance(pat_node, exp.Literal) and pat_node.is_string:
                pat = str(pat_node.this)
                if pat not in col_patterns.setdefault(col_name, []):
                    col_patterns[col_name].append(pat)

        for col_name, pats in col_patterns.items():
            if len(pats) >= 2:
                joined = " AND ".join(f"LIKE '{p}'" for p in pats)
                return (
                    False,
                    f"❌ [语义拦截] 禁止将单一实体名拆分为同列 `{col_name}` 多条模糊条件 ({joined})，"
                    f"以免误混入下辖区县或同名异院数据。请合并为单一完整 `LIKE '%<完整名称>%'`。",
                )
    return True, ""


def validate_quoted_non_ascii_identifiers(sql: str) -> Tuple[bool, str]:
    """ClickHouse 方言 AST 防线：非 ASCII（中文）别名/标识符必须使用反引号或双引号包裹。"""
    try:
        parsed = parse_one(sql, read="clickhouse")
    except Exception:
        return True, ""
    if not parsed:
        return True, ""

    for ident in parsed.find_all(exp.Identifier):
        name = str(ident.this or "")
        if name and not name.isascii() and not ident.args.get("quoted"):
            return (
                False,
                f"❌ [语法拦截] ClickHouse 中非 ASCII 标识符 `{name}` 必须用反引号包裹（写作 `{name}`），"
                f"否则会触发 Code 62 Unrecognized token。建议优先使用英文别名。",
            )
    return True, ""


def run_sql_linter_pipeline(sql: str) -> Tuple[bool, str]:
    """统一执行链式静态治理检查。"""
    for check_fn in (
        validate_pk_group_by,
        validate_dynamic_governance,
        validate_join_cartesian,
        validate_no_split_entity_like,
        validate_quoted_non_ascii_identifiers,
    ):
        ok, err = check_fn(sql)
        if not ok:
            return False, err
    return True, ""


class SQLLogicValidator:
    """[V150.0] AST 级 SQL 逻辑等价性与治理校验门面"""

    @staticmethod
    def are_equivalent(sql1: str, sql2: str, dialect: str = "clickhouse") -> Tuple[bool, str]:
        """深度逻辑对比：通过 AST 树判断两个 SQL 是否在语义上等价"""
        return check_sql_semantic_equivalence(sql1, sql2, dialect=dialect)

    @staticmethod
    def _load_governance_config() -> Dict[str, Any]:
        """向后兼容配置读取"""
        return load_governance_config()

    @staticmethod
    def agentic_linter(sql: str) -> Tuple[bool, str]:
        """框架级 SQL 治理引擎：由外部配置驱动，支持跨项目复用"""
        return run_sql_linter_pipeline(sql)


sql_validator = LazyProxy("sql_validator")
