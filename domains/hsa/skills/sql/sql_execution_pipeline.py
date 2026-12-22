"""
app/skills/sql_execution_pipeline.py
====================================
ClickHouse 物理审计 SQL 执行管道（Deep Module）
"""

from __future__ import annotations

import asyncio
import re
from typing import Any, Callable, Dict, Optional, Tuple
from loguru import logger

from app.api.perf_monitor import perf_monitor
from app.core.registry.skill_protocol import SkillResponse
from domains.hsa.infra.db_conn import SqlExecError
from app.skills.security import SQLGuardian, SecurityViolationError
from domains.hsa.skills.sql.sql_result_sanitizer import inject_tenant_administrative_isolation, sanitize_sql_results


def _try_resolve_metadata_probe(sql: str, return_raw: bool) -> Optional[Any]:
    probe_match = re.match(
        r"^\s*(?:DESC|DESCRIBE(?:\s+TABLE)?|SHOW\s+COLUMNS\s+FROM)\s+([a-zA-Z0-9_\.]+)",
        (sql or "").strip(),
        re.IGNORECASE,
    )
    if not probe_match:
        return None
    target_raw = probe_match.group(1).split(".")[-1].strip("`\"' ")
    from app.core.registry.schema_registry import schema_registry

    entry = schema_registry.get_table(target_raw)
    if not entry:
        return None
    field_data = [
        {"column_name": f["name"], "data_type": f.get("type", "String"), "comment": f.get("desc", "")}
        for f in entry.fields
    ]
    logger.info(
        f"🔍 [DEEP_MODULE] 捕获元数据探针 `{sql.strip()}`，自动映射单一事实源返回结构 ({len(field_data)} 列)"
    )
    if return_raw:
        return field_data
    return SkillResponse(
        status="SUCCESS",
        data=field_data,
        logic_summary=f"已成功通过 Schema 注册表解析表 `{target_raw}` 的物理字段结构。",
        affected_rows=len(field_data),
        trace_hint="Table schema resolved via SchemaRegistry deep seam.",
        security_verified=True,
        sql_logic=sql,
    ).model_dump()


_INFRA_UNAVAILABLE_MSG = "当前智能稽核服务暂时不可用，请稍后重试；如持续异常，请联系系统管理员。"
_INFRA_ERROR_FINGERPRINTS = (
    "404",
    "connection refused",
    "无法建立",
    "failed to establish",
    "max retries exceeded",
    "冷却窗口",
    "connection timed out",
    "timed out",
    "unreachable",
    "getaddrinfo failed",
)


def _is_infra_connection_error(err_str: str) -> bool:
    """识别底层数据引擎不可达或传输层熔断异常。"""
    low = (err_str or "").lower()
    return any(fp in low for fp in _INFRA_ERROR_FINGERPRINTS)


def _build_sql_error_payload(err_str: str, safe_sql: str, original_sql: str) -> Dict[str, Any]:
    if _is_infra_connection_error(err_str):
        logger.error(f"[INFRA_ERROR] 底层数据引擎不可达: {err_str[:200]}")
        return {
            "status": "ERROR",
            "error_message": _INFRA_UNAVAILABLE_MSG,
            "sql_logic": original_sql,
            "is_infra_error": True,
        }
    logger.error(f"[SQL_EXEC_ERROR] {err_str}")
    return {"status": "ERROR", "error_message": err_str, "sql_logic": safe_sql}


async def _execute_with_clickhouse_healing(
    run_sql: Callable[[str], Any],
    safe_sql: str,
    original_sql: str,
) -> Tuple[Optional[Any], str, Optional[Dict[str, Any]]]:
    try:
        return await run_sql(safe_sql), safe_sql, None
    except SqlExecError as first_err:
        err_str = str(first_err)
        if _is_infra_connection_error(err_str):
            return None, safe_sql, _build_sql_error_payload(err_str, safe_sql, original_sql)
        from domains.hsa.protocol.clickhouse_error_healer import heal_clickhouse_execution_error

        healed = heal_clickhouse_execution_error(safe_sql, err_str)
        if not healed or healed == safe_sql:
            return None, safe_sql, _build_sql_error_payload(err_str, safe_sql, original_sql)
        try:
            res = await run_sql(healed)
            logger.info("[SQL_HEALER] 数据库异常自愈成功，重试通过")
            return res, healed, None
        except SqlExecError as retry_err:
            final_err = str(retry_err)
            logger.error(f"[SQL_EXEC_ERROR] 自愈重试后仍失败: {final_err}")
            return None, healed, {"status": "ERROR", "error_message": final_err, "sql_logic": healed}


def _format_sql_success_response(result: Any, safe_sql: str, return_raw: bool, tolerance: int) -> Any:
    if return_raw:
        return sanitize_sql_results(result, tolerance=tolerance)
    from domains.hsa.reporting.row_totals_extractor import extract_structured_totals

    clean_data = sanitize_sql_results(result, tolerance=5)
    payload = SkillResponse(
        status="SUCCESS",
        data=clean_data,
        logic_summary="已成功穿透底层数据库，检索到相关审计证据。",
        affected_rows=len(result),
        trace_hint="Query executed successfully via Clickhouse.",
        security_verified=True,
        sql_logic=safe_sql,
    ).model_dump()
    if clean_data:
        payload["full_totals"] = extract_structured_totals(clean_data, sql=safe_sql)
    return payload


def _inject_default_time_window_for_discovery(sql: str) -> Optional[str]:
    """当 Discovery 探索查询未显式携带日期条件时，自动为主表查询注入安全时间窗口以利用分区裁剪。"""
    try:
        import sqlglot
        from sqlglot import exp
        from app.core.registry.schema_registry import schema_registry

        tree = sqlglot.parse_one(sql, read="clickhouse")
        main_table = schema_registry.get_main_table().lower()
        target_sel = None
        for sel in tree.find_all(exp.Select):
            tables = {(t.name or "").lower() for t in sel.find_all(exp.Table)}
            if main_table in tables or f"{main_table}_fixed" in tables:
                target_sel = sel
                break
        if target_sel is None:
            return None
        default_filter = schema_registry.get_default_time_filter(main_table) or "setl_time >= '2024-01-01'"
        cond = sqlglot.parse_one(default_filter, read="clickhouse")
        target_sel.where(cond, append=True, copy=False)
        return tree.sql(dialect="clickhouse")
    except Exception as exc:
        logger.debug(f"[SQL_GOVERNANCE] 默认时间窗自动注入跳过: {exc}")
        return None


def _relax_entity_eq_to_like(sql: str) -> Optional[str]:
    """当实体名称精确匹配返回 0 行时，将 `*_name = 'xxx'` 宽化为 `*_name LIKE '%xxx%'`。"""
    try:
        import sqlglot
        from sqlglot import exp

        tree = sqlglot.parse_one(sql, read="clickhouse")
        changed = False
        for eq in list(tree.find_all(exp.EQ)):
            col = eq.this
            lit = eq.expression
            if not isinstance(col, exp.Column) or not isinstance(lit, exp.Literal) or not lit.is_string:
                continue
            col_name = (col.name or "").lower()
            val = str(lit.this or "").strip()
            if (col_name.endswith("_name") or col_name in {"hospital", "drug"}) and len(val) >= 2:
                eq.replace(exp.Like(this=col.copy(), expression=exp.Literal.string(f"%{val}%")))
                changed = True
        return tree.sql(dialect="clickhouse") if changed else None
    except Exception as exc:
        logger.debug(f"[ZERO_ROW_RELAX] 宽化改写跳过: {exc}")
        return None


@perf_monitor.time_it("AUDIT_ENGINE")
async def execute_audit_sql_pipeline(
    sql: str,
    db_type: str = "clickhouse",
    return_raw: bool = False,
    tolerance: int = 1000,
    tenant_id: Optional[str] = None,
    expected_table: Optional[str] = None,
    client_getter: Optional[Callable[[], Any]] = None,
) -> Any:
    """内部物理执行逻辑 [V179.0] 增加 tenant_id 隔离 + expected_table 场景验证。"""
    if db_type.lower() != "clickhouse":
        return {"status": "ERROR", "error_message": "所请求的数据库类型暂不支持。", "sql_logic": sql}

    probe_res = _try_resolve_metadata_probe(sql, return_raw)
    if probe_res is not None:
        return probe_res

    try:
        from app.core.context import tenant_context
        from domains.hsa.infra.db_conn import get_clickhouse_client
        from app.skills.security import SQLComplexityError

        try:
            validated_sql = SQLGuardian.validate_sql(sql, tenant_id=tenant_id, expected_table=expected_table)
        except SQLComplexityError as comp_exc:
            if "setl_time" in str(comp_exc):
                patched_sql = _inject_default_time_window_for_discovery(sql)
                if patched_sql:
                    logger.info("🕒 [SQL_GOVERNANCE] Discovery 查询未带日期，已自动注入默认分区窗口 `setl_time >= '2024-01-01'`")
                    validated_sql = SQLGuardian.validate_sql(patched_sql, tenant_id=tenant_id, expected_table=expected_table)
                else:
                    raise
            else:
                raise
        t_id = tenant_context.get() or tenant_id
        safe_sql = inject_tenant_administrative_isolation(validated_sql, t_id)

        async def _run_sql(s_sql: str) -> Any:
            client = client_getter() if client_getter is not None else get_clickhouse_client()
            return await asyncio.to_thread(client.query, s_sql)

        result, executed_sql, err_payload = await _execute_with_clickhouse_healing(_run_sql, safe_sql, sql)
        if err_payload is not None:
            return err_payload

        if isinstance(result, list) and len(result) == 0:
            relaxed_sql = _relax_entity_eq_to_like(executed_sql)
            if relaxed_sql and relaxed_sql != executed_sql:
                try:
                    relaxed_valid = SQLGuardian.validate_sql(
                        relaxed_sql, tenant_id=tenant_id, expected_table=expected_table
                    )
                    relaxed_res = await _run_sql(relaxed_valid)
                    if isinstance(relaxed_res, list) and len(relaxed_res) > 0:
                        logger.info(
                            f"🔎 [ZERO_ROW_RELAX] 精确匹配 0 行，宽化实体 LIKE 重查命中 {len(relaxed_res)} 行"
                        )
                        result, executed_sql = relaxed_res, relaxed_valid
                    else:
                        from app.core.evaluation.badcase_collector import badcase_collector

                        badcase_collector.record("ZERO_ROW_ENTITY_MISS", sql, sql=relaxed_valid)
                except Exception as relax_exc:
                    logger.debug(f"[ZERO_ROW_RELAX] 宽化重查跳过: {relax_exc}")

        return _format_sql_success_response(result, executed_sql, return_raw, tolerance)
    except Exception as exc:
        err_str = str(exc)
        if isinstance(exc, SecurityViolationError):
            logger.debug(f"[SQL_GOVERNANCE] 执行拦截: {err_str}")
            return {"status": "ERROR", "error_message": err_str, "sql_logic": sql}
        if _is_infra_connection_error(err_str):
            return _build_sql_error_payload(err_str, sql, sql)
        logger.error(f"[SQL_EXEC_ERROR] {err_str}")
        return {"status": "ERROR", "error_message": err_str, "sql_logic": sql}
