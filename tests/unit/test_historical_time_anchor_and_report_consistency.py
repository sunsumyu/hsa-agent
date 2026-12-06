"""
tests/unit/test_historical_time_anchor_and_report_consistency.py
================================================================
回归测试：
1. SchemaManager / SchemaInjector / CoderPromptAssembler 的物理时间水位线 SSOT 注入
2. ClickHouseDialectHealer 对历史表过滤子句 now()/today() 的 AST 锚定改写
3. AuditIntentPlanner 对「短期内高频反复开取慢病药」的路由与滑窗约束
4. AuditReportRenderer 对显式 finding_count=0 的一致保留（不再被 len(raw_data) 覆盖）
"""

from datetime import datetime
from unittest.mock import MagicMock, patch

import sqlglot

from domains.hsa.agents.coder_prompt_assembler import build_schema_hint
from domains.hsa.planning.audit_intent_planner import AuditArchetype, AuditIntentPlanner
from domains.hsa.protocol.clickhouse_healer import ClickHouseDialectHealer
from domains.hsa.reporting.report_renderer import AuditReportRenderer
from domains.hsa.skills.schema.schema_injector import SchemaInjector
from domains.hsa.skills.schema.schema_manager import SchemaManager


def test_schema_manager_persists_and_exposes_time_bounds(tmp_path):
    """SchemaManager 同步并持久化表时间跨度，离线重加载不丢失。"""
    cache_file = tmp_path / "schema_cache.json"
    mock_client = MagicMock()

    def _fake_query(sql: str):
        if sql.startswith("DESCRIBE TABLE fqz_fymx_test"):
            return [
                {"name": "psn_no", "type": "String", "comment": "参保人"},
                {"name": "setl_time", "type": "String", "comment": "结算时间"},
            ]
        if "FROM fqz_fymx_test" in sql:
            return [{"min_t": "2021-05-03 11:41:27\t", "max_t": "2024-06-26 18:59:30\t", "row_count": 4955}]
        if sql.startswith("DESCRIBE TABLE"):
            return [{"name": "id", "type": "String", "comment": "ID"}]
        return []

    mock_client.query.side_effect = _fake_query

    with (
        patch.object(SchemaManager, "CACHE_PATH", str(cache_file)),
        patch("domains.hsa.skills.schema.schema_manager.get_clickhouse_client", return_value=mock_client),
    ):
        mgr = SchemaManager()
        bounds = mgr.get_table_time_bounds("fqz_fymx_test")
        assert bounds == {
            "time_field": "setl_time",
            "min_time": "2021-05-03 11:41:27",
            "max_time": "2024-06-26 18:59:30",
            "row_count": 4955,
        }

        reloaded = SchemaManager()
        assert reloaded.get_table_time_bounds("FQZ_FYMX_TEST") == bounds


def test_schema_injector_and_hint_expose_time_bounds():
    """SchemaInjector 与 build_schema_hint 注入真实时间跨度并禁止墙钟 now()/today()。"""
    fake_bounds = {
        "time_field": "setl_time",
        "min_time": "2021-05-03 11:41:27",
        "max_time": "2024-06-26 18:59:30",
        "row_count": 4955,
    }
    mock_mgr = MagicMock()
    mock_mgr.get_metadata.return_value = [
        {"table": "fqz_fymx_test", "field": "psn_no", "type": "String", "desc": "参保人"},
        {"table": "fqz_fymx_test", "field": "setl_time", "type": "String", "desc": "结算时间"},
    ]
    mock_mgr.get_table_time_bounds.side_effect = (
        lambda tbl: fake_bounds if tbl.lower() == "fqz_fymx_test" else None
    )

    with (
        patch("domains.hsa.skills.schema.schema_injector.schema_manager", mock_mgr),
        patch("domains.hsa.skills.schema.schema_manager.schema_manager", mock_mgr),
    ):
        injected = SchemaInjector().inject("乡镇卫生院门诊统筹费用明细")
        hint, primary_tbl, _ = build_schema_hint("乡镇卫生院门诊统筹费用明细")

    assert primary_tbl == "fqz_fymx_test"
    assert "2024-06-26 18:59:30" in injected
    assert "2024-06-26 18:59:30" in hint
    assert "now()" in hint


def test_clickhouse_healer_anchors_stale_now_in_where_only():
    """历史陈旧表过滤条件中的 now()/today() 被锚定到 max_time，SELECT 中的年龄计算不受影响。"""
    sql = (
        "SELECT dateDiff('year', toDate(brdy), today()) AS age, count(*) AS cnt "
        "FROM fqz_fymx_test "
        "WHERE toDateTime(substring(trim(setl_time), 1, 19)) >= subtractDays(now(), 90) "
        "AND toDate(substring(trim(setl_time), 1, 19)) <= today()"
    )
    bounds = {
        "FQZ_FYMX_TEST": {
            "min_time": "2021-05-03 11:41:27",
            "max_time": "2024-06-26 18:59:30",
        }
    }
    expr = sqlglot.parse_one(sql, read="clickhouse")
    anchored = ClickHouseDialectHealer.anchor_historical_clock(
        expr, time_bounds=bounds, reference_now=datetime(2026, 12, 6, 20, 0, 0)
    )
    out_sql = anchored.sql(dialect="clickhouse")

    assert "subtractDays(toDateTime('2024-06-26 18:59:30'), 90)" in out_sql
    assert "<= toDate('2024-06-26')" in out_sql
    # SELECT 投影里的 today() 保留原样
    assert "toDate(brdy), today()) AS age" in out_sql


def test_clickhouse_healer_skips_fresh_tables():
    """实时/近期表（max_time 在 30 天内）不改写 now()/today()。"""
    sql = "SELECT count(*) FROM fqz_fymx_test WHERE setl_time >= subtractDays(now(), 30)"
    bounds = {"FQZ_FYMX_TEST": {"min_time": "2026-01-01 00:00:00", "max_time": "2026-12-01 00:00:00"}}
    expr = sqlglot.parse_one(sql, read="clickhouse")
    anchored = ClickHouseDialectHealer.anchor_historical_clock(
        expr, time_bounds=bounds, reference_now=datetime(2026, 12, 6, 20, 0, 0)
    )
    assert "now()" in anchored.sql(dialect="clickhouse")


def test_intent_planner_routes_short_term_chronic_resale_to_drug_resale():
    """「短期内在多家不同定点医院或药店高频反复开取同一种慢病药」应路由到 DRUG_RESALE。"""
    q = (
        "帮我筛一下短期内在多家不同定点医院或药店高频反复开取同一种慢病药、"
        "累计购药量明显超出常规用药周期的参保人名单，按涉案总金额从高到低排前 10"
    )
    intent = AuditIntentPlanner.extract_intent(q)
    assert intent.archetype == AuditArchetype.DRUG_RESALE
    assert "now()/today()" in intent.enforcement_guidance


def test_report_renderer_respects_explicit_zero_finding_count():
    """上游确定性对账得出 finding_count=0 时，即使 raw_data 有 1 行空汇总也不得覆盖为 1 条。"""
    renderer = AuditReportRenderer()
    summary_row = [{"p95_baseline": float("nan"), "p50_baseline": float("nan"), "combo_cnt": 0, "max_sum_cnt": 0.0}]
    report = renderer.render(
        user_question="排查异常购药",
        llm_conclusion="本次核查未发现违规异常单据（违规记录数 0 条，涉及金额 ¥0.00）。",
        raw_data=summary_row,
        sql_query="SELECT quantile(0.95)(sum_cnt) AS p95_baseline, count(*) AS combo_cnt FROM fqz_fymx_test",
        total_amount=0.0,
        finding_count=0,
    )
    assert report.finding_count == 0
    assert "**发现条数**：0 条" in report.markdown
    assert "| 发现条数 | 0 条 |" in report.markdown
    assert "以上口径对应本次命中" not in report.markdown

    # 省略 finding_count 时保持对旧调用方的 len(raw_data) 兜底兼容
    legacy = renderer.render(
        user_question="排查异常购药",
        llm_conclusion="发现 1 名异常参保人。",
        raw_data=[{"psn_no": "P1", "det_item_fee_sumamt": 500.0}],
        sql_query="SELECT psn_no, det_item_fee_sumamt FROM fqz_fymx_test",
    )
    assert legacy.finding_count == 1
    assert legacy.total_amount == 500.0


def test_clickhouse_healer_unwraps_ungrouped_any_only_without_group_by():
    """无 GROUP BY 的明细 CTE 中混用 any()/anyLast() 时自动剥壳；有 GROUP BY 的聚合层保留原样。"""
    from domains.hsa.protocol.clickhouse_error_healer import heal_clickhouse_execution_error

    sql = (
        "WITH base AS ("
        "SELECT TRIM(psn_no) AS psn_no, any(TRIM(psn_name)) AS psn_name, anyLast(TRIM(hilist_name)) AS drug_name "
        "FROM fqz_fymx_test"
        ") "
        "SELECT psn_no, any(psn_name) AS psn_name, count(*) AS cnt FROM base GROUP BY psn_no"
    )
    healed = ClickHouseDialectHealer.heal(sql)
    assert "any(TRIM(psn_name))" not in healed
    assert "anyLast(TRIM(hilist_name))" not in healed
    assert "TRIM(psn_name) AS psn_name" in healed
    # 外层含 GROUP BY 的 any(psn_name) 必须保留
    assert "GROUP BY psn_no" in healed
    assert "any(psn_name) AS psn_name" in healed

    runtime_healed = heal_clickhouse_execution_error(
        sql, "Code: 215. DB::Exception: Column 'default.fqz_fymx_test.psn_no' is not under aggregate function"
    )
    assert runtime_healed is not None
    assert "any(TRIM(psn_name))" not in runtime_healed
