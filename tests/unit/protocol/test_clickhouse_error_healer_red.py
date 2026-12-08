"""
Red tests for clickhouse_error_healer deep module.
Follows Red -> Green -> Refactor cycle.
"""
import pytest
import asyncio


def test_clickhouse_error_healer_import_and_code6():
    from domains.hsa.protocol.clickhouse_error_healer import heal_clickhouse_execution_error

    sql_with_tab = "SELECT toDateTime('2024-01-01\t12:00:00') FROM test_table"
    err = "Code: 6. DB::Exception: CANNOT_PARSE_TEXT"

    healed = heal_clickhouse_execution_error(sql_with_tab, err)
    assert healed is not None
    assert "\t" not in healed
    assert "2024-01-01 12:00:00" in healed


def test_clickhouse_error_healer_code215():
    from domains.hsa.protocol.clickhouse_error_healer import heal_clickhouse_execution_error

    sql = "SELECT dept_name, count(*) FROM fqz_gz_jzsj_all_ql GROUP BY setl_id"
    err = "Code: 215. DB::Exception: Column 'dept_name' is not under aggregate function and not in GROUP BY"

    healed = heal_clickhouse_execution_error(sql, err)
    assert healed is not None
    assert "GROUP BY setl_id, dept_name" in healed


def test_clickhouse_error_healer_code184():
    from domains.hsa.protocol.clickhouse_error_healer import heal_clickhouse_execution_error

    sql = "SELECT count(*) AS setl_id FROM fqz_gz_jzsj_all_ql WHERE setl_id > 10"
    err = "Code: 184. DB::Exception: Aggregate function is found in WHERE in query"

    healed = heal_clickhouse_execution_error(sql, err)
    assert healed is not None
    assert "AS count_setl_id" in healed or "WHERE fqz_gz_jzsj_all_ql.setl_id" in healed or "setl_id" in healed


@pytest.mark.asyncio
async def test_execute_with_auto_heal_success():
    from domains.hsa.protocol.clickhouse_error_healer import execute_with_auto_heal

    call_count = 0

    async def mock_query(sql: str):
        nonlocal call_count
        call_count += 1
        if call_count == 1:
            raise RuntimeError("Code: 215. Column 'bad_col' is not under aggregate function and not in GROUP BY")
        return [{"ok": 1}]

    initial_sql = "SELECT bad_col, count(*) FROM t GROUP BY id"
    records, final_sql = await execute_with_auto_heal(mock_query, initial_sql)

    assert call_count == 2
    assert records == [{"ok": 1}]
    assert "bad_col" in final_sql


def test_heal_group_by_215_does_not_leak_across_ctes():
    """当报错来自无 GROUP BY 的内层 CTE `base` 时，严禁把列错塞进外层 `fp` 的 GROUP BY。"""
    from domains.hsa.protocol.clickhouse_error_healer import heal_clickhouse_execution_error

    sql = (
        "WITH base AS (SELECT psn_no AS psn_id, any(psn_name) AS psn_name FROM fqz_fymx_test), "
        "fp AS (SELECT psn_id, count(*) AS c FROM base GROUP BY psn_id) "
        "SELECT * FROM fp"
    )
    err = (
        "Code: 215. DB::Exception: Column 'default.fqz_fymx_test.psn_no' "
        "is not under aggregate function and not in GROUP BY keys. In query base."
    )
    healed = heal_clickhouse_execution_error(sql, err)
    assert healed is None or "GROUP BY psn_id, psn_no" not in healed


def test_heal_code43_unwraps_redundant_date_conversion_on_datetime():
    """当对 DateTime 列误套 toDateOrNull 报 Code 43 时，自动剥离冗余转换函数。"""
    from domains.hsa.protocol.clickhouse_error_healer import heal_clickhouse_execution_error

    sql = "SELECT toDateOrNull(start_date) AS adm, toDateOrNull(end_date) AS dscg FROM fqz_gz_jzsj_all_ql WHERE toDateOrNull(start_date) IS NOT NULL"
    err = (
        "Code: 43. DB::Exception: Illegal type DateTime of first argument of function toDateOrNull. "
        "Conversion functions with postfix 'OrZero' or 'OrNull' should take String or integer argument"
    )
    healed = heal_clickhouse_execution_error(sql, err)
    assert healed is not None
    assert "toDateOrNull" not in healed
    assert "start_date AS adm" in healed
    assert "end_date AS dscg" in healed


def test_heal_code_41_datetime_empty_comparison():
    from domains.hsa.protocol.clickhouse_error_healer import heal_clickhouse_execution_error

    sql = "SELECT psn_no FROM fqz_gz_jzsj_all_ql WHERE setl_time <> '' AND trim(setl_time) != ''"
    err = "Code: 41. DB::Exception: Cannot read DateTime: while converting '' to DateTime. (CANNOT_PARSE_DATETIME)"
    healed = heal_clickhouse_execution_error(sql, err)
    assert healed is not None
    assert "''" not in healed
    assert "trim(" not in healed.lower()
    assert "NOT (setl_time IS NULL)" in healed or "setl_time IS NOT NULL" in healed


def test_heal_code_43_string_date_passed_to_format_datetime():
    from domains.hsa.protocol.clickhouse_error_healer import heal_clickhouse_execution_error

    sql = "SELECT formatDateTime(setl_time, '%Y-%m') AS ym FROM fqz_fymx_test"
    err = "Code: 43. DB::Exception: Illegal type String of first argument of function formatDateTime. (ILLEGAL_TYPE_OF_ARGUMENT)"
    healed = heal_clickhouse_execution_error(sql, err)
    assert healed is not None
    assert "todatetime(substring(trim(setl_time), 1, 19))" in healed.lower()


def test_heal_code_53_join_type_mismatch():
    from domains.hsa.protocol.clickhouse_error_healer import heal_clickhouse_execution_error

    sql = "SELECT a.psn_no FROM fqz_gz_jzsj_all_ql a JOIN fqz_fymx_test b ON a.setl_id = b.setl_id"
    err = "Code: 53. DB::Exception: Type mismatch in IN or JOIN section. (TYPE_MISMATCH)"
    healed = heal_clickhouse_execution_error(sql, err)
    assert healed is not None
    assert "toString(a.setl_id) = toString(b.setl_id)" in healed
