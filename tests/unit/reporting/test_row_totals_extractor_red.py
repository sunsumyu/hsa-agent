"""
Red test for app/reporting/row_totals_extractor.py
Testing deep module extraction of DB row set totals, aggregate column detection, and ROLLUP deconstruction.
"""
import pytest
from domains.hsa.reporting.row_totals_extractor import (
    extract_db_totals,
    extract_report_totals,
    detect_count_column,
    detect_amount_column,
)


class TestRowTotalsExtractorDeepModule:
    def test_empty_rows_returns_zeros(self):
        cnt, amt = extract_db_totals([])
        assert cnt == 0
        assert amt == 0.0

        cnt, amt = extract_db_totals(None)
        assert cnt == 0
        assert amt == 0.0

    def test_plain_detail_rows(self):
        rows = [
            {"psn_name": "A", "det_item_fee_sumamt": 150.0},
            {"psn_name": "B", "det_item_fee_sumamt": 250.0},
        ]
        cnt, amt = extract_db_totals(rows)
        assert cnt == 2
        assert amt == 400.0

    def test_aggregate_count_column_detection(self):
        rows = [
            {"item_name": "药A", "total_records": 10, "medfee_sum": 500.0},
            {"item_name": "药B", "total_records": 20, "medfee_sum": 1000.0},
        ]
        cnt, amt = extract_db_totals(rows)
        assert cnt == 30
        assert amt == 1500.0

    def test_rollup_and_summary_row_dedup(self):
        rows = [
            {"dept": "内科", "record_count": 5, "total_amt": 500.0},
            {"dept": "外科", "record_count": 5, "total_amt": 500.0},
            {"dept": "全库总计", "record_count": 10, "total_amt": 1000.0},
        ]
        cnt, amt = extract_db_totals(rows)
        # Should prioritize summary row instead of double-counting
        assert cnt == 10
        assert amt == 1000.0

    def test_cnt_column_excluded_from_record_count(self):
        # fqz_fymx_test.cnt represents medicine quantity, NOT record count!
        first_row = {"hilist_name": "阿莫西林", "cnt": 100, "det_item_fee_sumamt": 50.0}
        detected = detect_count_column(first_row)
        assert detected is None or detected != "cnt"


class TestExtractReportTotals:
    """报告对账入口：计数口径保持不变，金额列按 SQL 投影的源列名补识别"""

    def test_anonymous_amount_alias_is_reconciled(self):
        sql = (
            "SELECT psn_no, sum(det_item_fee_sumamt) AS abnormal_value FROM fqz_fymx_test "
            "WHERE det_item_fee_sumamt > 1000 GROUP BY psn_no"
        )
        rows = [{"psn_no": "P1", "abnormal_value": 880.5}, {"psn_no": "P2", "abnormal_value": 119.5}]

        # 修复前：列名不含金额语义，金额被确定性核算为 0
        assert extract_db_totals(rows) == (2, 0.0)
        assert extract_report_totals(rows, sql) == (2, 1000.0)

    def test_amount_alias_resolved_through_cte(self):
        sql = (
            "WITH base AS (SELECT psn_no, sum(det_item_fee_sumamt) AS total_fee FROM t GROUP BY psn_no) "
            "SELECT psn_no, total_fee AS v FROM base"
        )
        assert extract_report_totals([{"psn_no": "P1", "v": 10.0}], sql) == (1, 10.0)

    def test_count_semantics_unchanged(self):
        """AST 计数探测会把 times 识别为计数列并求和；报告口径保持按结果行数计"""
        sql = "SELECT psn_no, count(*) AS times, sum(det_item_fee_sumamt) AS fee FROM t GROUP BY psn_no"
        rows = [{"psn_no": "P1", "times": 4, "fee": 10.0}, {"psn_no": "P2", "times": 5, "fee": 2.5}]

        assert extract_db_totals(rows, sql=sql) == (9, 12.5)
        assert extract_report_totals(rows, sql) == (2, 12.5)

    def test_non_amount_sum_is_not_mistaken_for_amount(self):
        sql = "SELECT psn_no, sum(cnt) AS total_qty FROM t GROUP BY psn_no"
        assert extract_report_totals([{"psn_no": "P1", "total_qty": 30}], sql) == (1, 0.0)

    def test_unparsable_or_missing_inputs_keep_existing_behaviour(self):
        rows = [{"psn_no": "P1", "abnormal_value": 880.5}]
        assert extract_report_totals(rows, "这不是 SQL @@@ [") == (1, 0.0)
        assert extract_report_totals(rows) == (1, 0.0)
        assert extract_report_totals([], "SELECT 1") == (0, 0.0)
