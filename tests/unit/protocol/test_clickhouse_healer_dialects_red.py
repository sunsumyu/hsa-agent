import pytest
import sqlglot
from domains.hsa.protocol.clickhouse_healer import ClickHouseDialectHealer


def test_healer_repairs_mysql_datediff_and_ifnull():
    sql = "SELECT DATEDIFF(end_date, start_date) AS diff_days, IFNULL(amt, 0) AS safe_amt FROM fqz_fymx_test"
    healed = ClickHouseDialectHealer.heal(sql)
    assert "dateDiff('day', start_date, end_date)" in healed
    assert "ifNull(amt, 0)" in healed


def test_healer_repairs_mysql_year_month_and_curdate():
    sql = "SELECT YEAR(setl_time) AS y, MONTH(setl_time) AS m, CURDATE() AS today_dt FROM fqz_fymx_test"
    healed = ClickHouseDialectHealer.heal(sql)
    assert "toYear(setl_time)" in healed
    assert "toMonth(setl_time)" in healed
    assert "today()" in healed


def test_healer_repairs_group_concat():
    sql = "SELECT GROUP_CONCAT(hilist_name) AS drugs FROM fqz_fymx_test"
    healed = ClickHouseDialectHealer.heal(sql)
    assert "arrayStringConcat(groupUniqArray(hilist_name)" in healed


def test_healer_heal_expression_method_exists():
    expr = sqlglot.parse_one("SELECT DATEDIFF(end_date, start_date) FROM fqz_fymx_test", read="clickhouse")
    healed_expr = ClickHouseDialectHealer.heal_expression(expr)
    sql_out = healed_expr.sql(dialect="clickhouse")
    assert "dateDiff('day', start_date, end_date)" in sql_out


def test_heal_additional_mysql_oracle_dialect_funcs():
    sql = (
        "SELECT NVL(psn_no, 'unknown'), ISNULL(diag, 'none'), "
        "STR_TO_DATE(setl_time, '%Y-%m-%d') FROM fqz_gz_jzsj_all_ql "
        "WHERE REGEXP_LIKE(med_type, '^2')"
    )
    out = ClickHouseDialectHealer.heal(sql)
    assert "ifNull(psn_no, 'unknown')" in out
    assert "ifNull(diag, 'none')" in out
    assert "parseDateTimeBestEffortOrNull(setl_time)" in out
    assert "match(med_type, '^2')" in out


def test_heal_datetime_empty_and_trim_on_start_end_date():
    sql = "SELECT psn_no FROM fqz_gz_jzsj_all_ql WHERE start_date <> '' AND trim(end_date) != ''"
    out = ClickHouseDialectHealer.heal(sql)
    assert "''" not in out
    assert "trim(" not in out.lower()
    assert "IS NULL" in out or "IS NOT NULL" in out


def test_heal_string_numeric_ipt_days():
    sql = "SELECT fixmedins_code, AVG(ipt_days) AS avg_days FROM fqz_gz_jzsj_all_ql WHERE ipt_days > 15 GROUP BY fixmedins_code"
    out = ClickHouseDialectHealer.heal(sql)
    assert "AVG(toFloat64OrZero(ipt_days))" in out
    assert "toFloat64OrZero(ipt_days) > 15" in out


def test_heal_tab_trim_on_gend():
    sql = "SELECT psn_no FROM fqz_fymx_test WHERE trim(gend) = '1'"
    out = ClickHouseDialectHealer.heal(sql)
    assert "replaceAll(TRIM(gend), '\\t', '') = '1'" in out or "replaceAll(trim(gend), '\\t', '') = '1'" in out


def test_heal_division_by_zero_guards_non_constant_denominator():
    sql = "SELECT sum_amt / total_cnt AS avg_amt, sum_amt / 100 AS pct FROM fqz_gz_jzsj_all_ql"
    out = ClickHouseDialectHealer.heal(sql)
    assert "nullIf(total_cnt, 0)" in out or "NULLIF(total_cnt, 0)" in out
    assert "sum_amt / 100" in out
