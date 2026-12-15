"""
[SPEC-227 / Matt Pocock Deep Module] SQL 物理注入防御、AST 语法树安全审计与算力复杂度审计深模块

合并职责：
1. ``SQLInjectionGuard``：输入非空检查、NoSQL/Mongo 操作符物理拦截及堆叠查询分号防御
2. ``SQLASTSecurityAuditor``：sqlglot AST 解析、恒假条件探测、表白名单、DDL/DML 节点审计、大小写对齐、租户隔离注入
3. ``audit_expression_complexity``：18GB 大表分区裁剪与 Heavy JOIN 算力拦截
"""

from __future__ import annotations

import re
from typing import List, Optional, Set

import sqlglot
from loguru import logger
from sqlglot import exp

from app.core.registry.schema_registry import schema_registry
from app.skills.security import SecurityViolationError


class SQLInjectionGuard:
    """输入清洗与物理防注入深模块"""

    MONGO_OPERATORS = (
        "$gte", "$lte", "$gt", "$lt", "$eq", "$ne",
        "$in", "$nin", "$or", "$and", "$regex",
    )

    @classmethod
    def clean_and_check_injection(cls, sql: str) -> str:
        """物理校验并清洗输入 SQL，拦截 NoSQL 操作符与堆叠查询。"""
        if not sql:
            raise SecurityViolationError("SQL 内容不能为空")

        clean_sql = sql.strip()
        logger.info(f"🕵️ [SQLGuardian] 正在校验原始 SQL: {clean_sql[:300]}...")
        clean_sql = sql.replace("\\n", "\n").strip().rstrip(";； \n\r\t")

        for op in cls.MONGO_OPERATORS:
            if op in clean_sql:
                logger.error(f"[SECURITY] 检测到 MongoDB 操作符 {op} 混入 SQL")
                raise SecurityViolationError(
                    f"物理拦截：SQL 中混入了 MongoDB/NoSQL 操作符 `{op}`。"
                    f"ClickHouse SQL 不支持 `{{'$gte': '2024-01-01'}}` 这种语法，"
                    f"请改写为 `setl_time >= '2024-01-01'` 这种标准 SQL 比较语法。"
                )

        temp_sql = re.sub(r"'(?:''|[^'])*'", "", clean_sql)
        temp_sql = re.sub(r'"(?:""|[^"])*"', "", temp_sql)
        if ";" in temp_sql or "；" in temp_sql:
            logger.error(f"[SECURITY] 检测到非法堆叠查询攻击! [Raw]: {repr(sql)} | [Cleaned]: {repr(clean_sql)}")
            raise SecurityViolationError("物理拦截：检测到堆叠查询意图，系统已拒绝执行。")

        return clean_sql


class SQLASTSecurityAuditor:
    """SQL AST 语法树深度安全审计器"""

    ALLOWED_KEYS = ("select", "with", "show", "describe", "explain", "union")
    FORBIDDEN_NODES = (exp.Drop, exp.Update, exp.Delete, exp.Alter, exp.Create, exp.Insert)

    @classmethod
    def parse_ast(cls, clean_sql: str) -> exp.Expression:
        """将清洗后的 SQL 解析为 ClickHouse 方言 AST 语法树，解析失败直接抛出 SecurityViolationError。"""
        try:
            return sqlglot.parse_one(clean_sql, read="clickhouse")
        except Exception as pe:
            logger.error(f"[SECURITY] SQL 框架解析失败: {pe}")
            raise SecurityViolationError(f"物理语法解析失败：{str(pe)}。请检查 SQL 结构是否完整。")

    @classmethod
    def audit_contradiction(cls, clean_sql: str) -> None:
        """调用 ContradictionDetector 探测恒假互斥条件（如性别既男又女、区间矛盾），防零结果假阴性。"""
        from app.core.guardrails.contradiction_detector import ContradictionDetector
        contra_violation = ContradictionDetector.detect(clean_sql)
        if contra_violation:
            logger.error(f"[SECURITY] 发现逻辑恒假矛盾条件: {contra_violation.message}")
            raise SecurityViolationError(f"物理拦截：{contra_violation.message}")

    @classmethod
    def audit_table_whitelist(cls, expression: exp.Expression) -> None:
        """校验 SQL AST 中引用的物理表名：自动放行系统表与 CTE 临时表别名，拦截禁用或未注册幻觉表。"""
        from app.core.tool_engine.grounder import SchemaGrounder

        forbidden_tables = {t.lower() for t in schema_registry.get_forbidden_table_names()}
        valid_prefixes = tuple(p.lower() for p in schema_registry.get_valid_prefixes())

        policy_allowed: Set[str] = set()
        try:
            from app.core.governance.policy_engine import get_governance_policy

            policy_allowed = {t.lower() for t in get_governance_policy().sql.allowed_tables}
        except Exception:
            policy_allowed = set()

        # 收集所有的 CTE 别名，避免误判为物理幻觉表
        cte_names: Set[str] = set()
        for cte in expression.find_all(exp.CTE):
            if cte.alias:
                cte_names.add(cte.alias.lower())

        for table in expression.find_all(exp.Table):
            table_name = table.name.lower()
            is_system_db = bool(table.db and table.db.lower() in {"system", "information_schema"})
            if is_system_db or table_name in cte_names or table_name in {"dual"}:
                continue
            if table_name in forbidden_tables:
                logger.error(f"[SECURITY] 发现物理不存在的幻觉表: {table_name}")
                raise SecurityViolationError(
                    f"物理拦截：表 `{table_name}` 是虚假幻觉表！{SchemaGrounder.get_registered_tables_hint()}。"
                )
            if policy_allowed:
                if table_name not in policy_allowed:
                    logger.error(f"[SECURITY] 表不在治理策略白名单中: {table_name}")
                    raise SecurityViolationError(
                        f"物理拦截：表 `{table_name}` 未在治理策略允许列表内。"
                    )
                continue
            if not any(table_name.startswith(p) for p in valid_prefixes):
                logger.error(f"[SECURITY] 发现物理不存在的幻觉表: {table_name}")
                raise SecurityViolationError(
                    f"物理拦截：表 `{table_name}` 是虚假幻觉表！{SchemaGrounder.get_registered_tables_hint()}。"
                )

    @classmethod
    def audit_expected_table(cls, expression: exp.Expression, expected_table: Optional[str] = None) -> None:
        """场景-表映射强制对撞：当指定预期物理表时，校验 SQL 是否真实命中了该表而非错选相似表。"""
        if not expected_table:
            return

        used_tables = cls.extract_tables(expression)
        expected_lower = expected_table.lower()
        if expected_lower not in used_tables and len(used_tables) > 0:
            wrong_tables = [t for t in used_tables if t != expected_lower]
            logger.error(f"[SECURITY] 场景-表映射违规! 预期: {expected_table}, 实际: {wrong_tables}")
            raise SecurityViolationError(
                f"【表选择强制拦截】检测到场景-表映射违规！\n"
                f"预期表: `{expected_table}`\n"
                f"实际使用的表: `{wrong_tables}`\n"
                f"根据场景关键词分析，当前查询**必须使用 `{expected_table}`**。\n"
                f"请修改 SQL 中的 FROM/JOIN 子句，将 `{wrong_tables[0]}` 替换为 `{expected_table}`。"
            )

    @classmethod
    def audit_disallowed_nodes(cls, expression: exp.Expression) -> None:
        """递归遍历 AST 节点树：仅允许只读查询根类型，并深度拦截子查询中嵌套的 DDL/DML 节点。"""
        if expression.key not in cls.ALLOWED_KEYS:
            logger.warning(f"[SECURITY] 拦截到非查询意图节点 key: {expression.key}")
            raise SecurityViolationError(f"物理拦截：检测到非法 DDL/DML 意图 [{expression.key}]。")

        for node in expression.walk():
            if isinstance(node, cls.FORBIDDEN_NODES):
                logger.error(f"[SECURITY] 在 AST 深层探测到非法节点: {type(node)}")
                raise SecurityViolationError(f"物理拦截：在 SQL 内部发现非法操作节点 {type(node).__name__}。")

    @classmethod
    def align_table_case(cls, expression: exp.Expression) -> None:
        """比对 SchemaRegistry 注册表，自动修正 ClickHouse 大小写敏感引发的物理表名大小写偏差。"""
        all_physical_tables = {t.lower(): t for t in schema_registry.get_all_table_names()}
        for table_node in expression.find_all(exp.Table):
            t_name = table_node.name
            if not t_name:
                continue
            t_name_lower = t_name.lower()
            if t_name_lower in all_physical_tables:
                actual_name = all_physical_tables[t_name_lower]
                if table_node.this.this != actual_name:
                    logger.warning(
                        f"🔧 [SQLGuardian] 检测到表名大小写差异，已自动修正: {table_node.this.this} -> {actual_name}"
                    )
                    table_node.this.set("this", actual_name)

    @classmethod
    def inject_tenant_isolation(cls, expression: exp.Expression, tenant_id: Optional[str] = None) -> exp.Expression:
        """行政区划隔离注入：当未显式过滤统筹区字段时，通过 AST 向 SELECT 强制追加 `aaa027 = tenant_id`。"""
        if not tenant_id:
            return expression

        where_clause = expression.find(exp.Where)
        where_str = str(where_clause).upper() if where_clause else ""

        if "AAA027" in where_str or "ADMIN_DIVISION" in where_str:
            return expression

        if isinstance(expression, exp.Select):
            return expression.where(f"aaa027 = '{tenant_id}'", append=True)

        return expression

    @classmethod
    def extract_tables(cls, expression: exp.Expression) -> List[str]:
        """提取 AST 中所有以 `fqz_` 前缀开头的真实医保数仓物理表名（小写去重前序列表）。"""
        tables = []
        for table_node in expression.find_all(exp.Table):
            table_name = table_node.name.lower()
            if table_name.startswith("fqz_"):
                tables.append(table_name)
        return tables


def audit_expression_complexity(expression: exp.Expression) -> None:
    """[基于 AST 的算力审计] 识别大表、索引键与时间分区裁剪，防止全表扫描或 Heavy JOIN OOM。"""
    from app.skills.security import SQLComplexityError

    joins = list(expression.find_all(exp.Join))
    table_names = [(t.name or "").upper() for t in expression.find_all(exp.Table)]

    main_table = schema_registry.get_main_table().upper()
    large_tables = [main_table, f"{main_table}_FIXED"]
    if not any(t in large_tables for t in table_names):
        return

    has_index_filter = False
    has_time_filter = False

    full_sql_upper = str(expression).upper()
    for predicate in expression.find_all((exp.EQ, exp.In, exp.GT, exp.GTE, exp.LT, exp.LTE, exp.Between)):
        pred_str = str(predicate).upper()
        if "PSN_NO" in pred_str or "SETL_ID" in pred_str:
            has_index_filter = True
        if any(tf in pred_str for tf in ["SETL_TIME", "START_DATE", "END_DATE"]):
            has_time_filter = True

    if not has_time_filter and any(tf in full_sql_upper for tf in ["SETL_TIME", "START_DATE", "END_DATE"]):
        where_clause = expression.find(exp.Where)
        if where_clause and any(tf in str(where_clause).upper() for tf in ["SETL_TIME", "START_DATE", "END_DATE"]):
            has_time_filter = True

    is_heavy_join = False
    if joins:
        catalog_tables = {"FQZ_DRUG_MCS_INFO_LIST", "FQZ_ALL_YY_YD_1"}
        for join_node in joins:
            if hasattr(join_node.this, "name"):
                join_table = (join_node.this.name or "").upper()
                if join_table and (join_table in large_tables or join_table not in catalog_tables):
                    is_heavy_join = True
                    break

    if is_heavy_join and not has_index_filter:
        raise SQLComplexityError(
            "物理算力拦截：检测到大表间关联操作。为防止 OOM，必须显式提供 psn_no 过滤条件（Investigation 模式）。"
        )

    if not has_index_filter and not has_time_filter:
        raise SQLComplexityError(
            "物理算力拦截：在扫描 18GB 流水表执行 Discovery 任务时，必须显式提供 setl_time 或 start_date 时间区间（推荐 '2024-01-01' 起）以利用 ClickHouse 分区裁剪性能。"
        )
