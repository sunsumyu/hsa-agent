# -*- coding: utf-8 -*-
"""工业级输出治理三层闭环测试：Schema 语义加载、sqlglot 列血缘、双态规划与出口哨兵告警。"""

from unittest.mock import patch

from domains.hsa.agents.planner_evaluator import (
    parse_planner_dual_response,
    parse_planner_response,
    sanitize_methodology_for_business,
)
from domains.hsa.reporting.business_column_mapper import (
    infer_sql_column_labels,
    map_column_label,
    map_table_label,
)
from domains.hsa.reporting.findings_section_builder import build_findings_section
from domains.hsa.reporting.report_renderer import AuditReportRenderer
from domains.hsa.reporting.scope_section_builder import build_scope_section
from app.skills.security import protocol_filter


def test_dynamic_schema_registry_mapping():
    """验证动态加载 domains/hsa/configs/schema_registry.yaml 中的表别名与字段中文语义。"""
    assert map_column_label("fund_pay_sumamt") == "基金支付总额"
    assert map_column_label("ipt_days") == "住院天数"
    assert map_table_label("fqz_all_yy_yd_1") == "机构月度指标表"


def test_sqlglot_column_lineage_inference_prevents_generic_collisions():
    """验证 sqlglot AST 列血缘可对任意英文别名反推精确中文列名，避免撞名为业务指标。"""
    sql = (
        "SELECT psn_no AS pid, SUM(medfee_sumamt) AS total, "
        "COUNT(DISTINCT fixmedins_code) AS org_c "
        "FROM fqz_gz_jzsj_all_ql GROUP BY psn_no"
    )
    labels = infer_sql_column_labels(sql)
    assert labels["pid"] == "参保人编号"
    assert labels["total"] == "医疗总费用（合计）"
    assert labels["org_c"] == "定点机构编码（去重计数）"

    md = build_findings_section(
        raw_data=[{"pid": "P1", "total": 1800.0, "org_c": 4}],
        total_amount=1800.0,
        finding_count=1,
        sql_query=sql,
    )
    assert "| 参保人编号 | 医疗总费用（合计） | 定点机构编码（去重计数） |" in md
    for leaked in ("pid", "total", "org_c", "业务指标"):
        assert leaked not in md


def test_planner_dual_response_splits_business_scope_and_methodology():
    """验证 Planner 响应可拆分为业务口径与技术方案，同时保持 parse_planner_response 向后兼容。"""
    llm_output = (
        "### BUSINESS_SCOPE\n"
        "核查短期内在 3 家及以上不同医药机构高频配取同一种慢病药的参保人，按累计涉案金额排序。\n\n"
        "### METHODOLOGY\n"
        "以 psn_no + drug_name 为核算单元，在 90 天窗口内统计 SUM(cnt) 及 COUNT(DISTINCT fixmedins_code) >= 3。\n\n"
        "### TASKS\n"
        "1. 调用 execute_audit_sql 按 psn_no 分组统计\n"
        "2. 按总金额降序输出前 10 名\n"
    )
    b_scope, meth, tasks = parse_planner_dual_response(llm_output)
    assert "3 家及以上" in b_scope
    assert "SUM(cnt)" not in b_scope
    assert "SUM(cnt)" in meth
    assert len(tasks) == 2

    compat_meth, compat_tasks = parse_planner_response(llm_output)
    assert compat_meth == meth
    assert compat_tasks == tasks


def test_scope_and_report_prefer_business_scope_and_sanitize_fallback():
    """验证默认用户视图优先展示 business_scope，未传时自动净化 SUM(cnt) 等技术表达。"""
    scope_with_dual = build_scope_section(
        table_info="fqz_gz_jzsj_all_ql",
        methodology="按 psn_no 分组统计 SUM(cnt) >= 6",
        business_scope="按参保人统计 90 天内购药频次达到 6 次及以上的异常记录。",
    )
    assert "按参保人统计 90 天内购药频次达到 6 次及以上的异常记录。" in scope_with_dual
    assert "SUM(cnt)" not in scope_with_dual

    sanitized = sanitize_methodology_for_business("对 `psn_no` 统计 SUM(cnt) 并从 fqz_fymx_test 过滤")
    assert "SUM(cnt)" not in sanitized
    assert "fqz_fymx_test" not in sanitized
    assert "psn_no" not in sanitized
    assert "频次/数量（合计）" in sanitized

    renderer = AuditReportRenderer()
    report = renderer.render(
        user_question="排查慢病超周期囤药",
        llm_conclusion="经核查发现异常。",
        raw_data=[{"total": 500.0}],
        sql_query="SELECT SUM(medfee_sumamt) AS total FROM fqz_gz_jzsj_all_ql",
        table_info="fqz_gz_jzsj_all_ql",
        total_amount=500.0,
        finding_count=1,
        methodology="按 psn_no 统计 SUM(cnt)",
        business_scope="筛查短期高频超周期购药异常记录。",
    )
    assert "筛查短期高频超周期购药异常记录。" in report.markdown
    assert "| 医疗总费用（合计） |" in report.markdown
    assert "SUM(cnt)" not in report.markdown

    # 管理员视图仍可看到完整技术 methodology
    admin_report = renderer.render(
        user_question="排查慢病超周期囤药",
        llm_conclusion="经核查发现异常。",
        raw_data=[{"total": 500.0}],
        sql_query="SELECT SUM(medfee_sumamt) AS total FROM fqz_gz_jzsj_all_ql",
        table_info="fqz_gz_jzsj_all_ql",
        total_amount=500.0,
        finding_count=1,
        methodology="按 psn_no 统计 SUM(cnt)",
        business_scope="筛查短期高频超周期购药异常记录。",
        include_internal_metadata=True,
    )
    assert "SUM(cnt)" in admin_report.markdown


def test_protocol_filter_logs_warning_sentinel_on_leak():
    """验证 protocol_filter 出口哨兵在命中漏网技术标识或 SQL 关键字时记录 warning 告警。"""
    with patch("app.skills.security.protocol_filter.logger") as mock_logger:
        out = protocol_filter.sanitize("SELECT psn_no FROM fqz_fymx_test")
    assert "fqz_fymx_test" not in out
    assert "SELECT" not in out
    mock_logger.warning.assert_called_once()
    assert "OutputSentinel" in mock_logger.warning.call_args[0][0]


def test_technical_meta_sentences_stripped_from_restricted_scope_and_sentinel():
    """验证库内字段缺失/替代等纯中文技术元语在普通用户口径与出口门禁中被彻底拦截。"""
    leaked_text = (
        "核查短期内在 3 家及以上定点机构高频购药的参保人。"
        "因库内费用明细未保存基金支付字段，金额口径以明细项目费用总额替代。"
    )
    cleaned = protocol_filter.strip_technical_meta_sentences(leaked_text)
    assert "3 家及以上定点机构高频购药" in cleaned
    assert "未保存基金支付字段" not in cleaned
    assert "字段" not in cleaned

    restricted_scope = build_scope_section(
        table_info="fqz_gz_jzsj_all_ql",
        methodology="按 psn_no 汇总，因库内费用明细未保存基金支付字段，金额口径以明细项目费用总额替代。",
        user_question="排查跨院高频购药参保人",
        is_restricted=True,
    )
    assert "未保存基金支付字段" not in restricted_scope
    assert "排查跨院高频购药参保人" in restricted_scope


def test_quantile_and_quantity_columns_distinct_labels_without_currency_symbol():
    """验证分位数量列不撞名且非金额浮点数不误加人民币符号 ¥。"""
    md = build_findings_section(
        raw_data=[
            {
                "drug_code": "ZD01",
                "drug_name": "益母草颗粒",
                "psn_drug_pairs": 460,
                "p95_buy_cnt": 3.0,
                "p95_total_qty": 20.0,
                "p95_daily_qty": 20.0,
                "total_amt": 1280.5,
            }
        ],
        total_amount=1280.5,
        finding_count=1,
        sql_query=(
            "SELECT drug_code, any(drug_name) AS drug_name, count(*) AS psn_drug_pairs, "
            "quantile(0.95)(buy_cnt) AS p95_buy_cnt, "
            "quantile(0.95)(total_qty) AS p95_total_qty, "
            "quantile(0.95)(CASE WHEN span_days > 0 THEN total_qty / span_days ELSE total_qty END) AS p95_daily_qty, "
            "sum(det_item_fee_sumamt) AS total_amt "
            "FROM base GROUP BY drug_code"
        ),
    )
    assert "| 药品编码 | 药品名称 | 参保人-药品对数 | 购药次数（95分位） | 累计购药量（95分位） | 日均购药量（95分位） | 明细金额（合计） |" in md
    assert "数量/频次" not in md
    assert "¥3.00" not in md
    assert "¥20.00" not in md
    assert "| 3.00 | 20.00 | 20.00 | ¥1,280.50 |" in md
