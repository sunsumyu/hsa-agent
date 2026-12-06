"""
Unit tests for app/reporting/policy_matcher.py.
"""
import pytest
from domains.hsa.reporting.policy_matcher import (
    match_policies,
    match_oral_policy,
    match_icd_codes,
    build_zero_finding_boundary,
    build_positive_finding_boundary,
    describe_statistical_baseline,
    extract_threshold_facts,
    match_visualization,
    build_actionable_steps,
)


class TestMatchPolicies:
    def test_default_when_no_keywords(self):
        result = match_policies("random question xyz")
        assert "735" in result

    def test_pharmacy_inventory(self):
        result = match_policies("进销存库存倒挂")
        assert "735" in result

    def test_duplicate_testing(self):
        result = match_policies("重复检查增强ct")
        assert "互认" in result

    def test_drg_dedup(self):
        result = match_policies("分解住院再次住院DRG")
        assert result.count("48号") == 1

    def test_surgery(self):
        result = match_policies("主刀医师连轴转物理极限")
        assert "18号" in result or "手术" in result

    def test_family_fraud(self):
        result = match_policies("家族套保团伙药贩子")
        assert "刑法" in result or "诈骗" in result

    def test_multiple_categories_joined(self):
        result = match_policies("进销存和重复检查")
        assert "；" in result


class TestMatchOralPolicy:
    def test_dental_returns_policy(self):
        result = match_oral_policy("检查口腔拔牙种植")
        assert len(result) > 10

    def test_non_dental_returns_empty(self):
        assert match_oral_policy("check store inventory") == ""


class TestMatchIcdCodes:
    def test_unrelated_question_makes_no_claim(self):
        """提问未涉及任何编码体系时不作声明，不得默认套用高血压/糖尿病编码"""
        assert match_icd_codes("random audit xyz") == ""

    def test_dental(self):
        assert "K02" in match_icd_codes("检查口腔拔牙")

    def test_icu(self):
        assert match_icd_codes("ICU重症") != ""

    def test_therapy(self):
        assert match_icd_codes("理疗推拿按摩") != ""


class TestBuildZeroFindingBoundary:
    def test_contains_boundary_header(self):
        result = build_zero_finding_boundary("random", 10000, "2025-01-01", "2025-06-30")
        assert len(result) > 100
        assert "10,000" in result

    def test_uses_table_info(self):
        result = build_zero_finding_boundary(
            "random", 5000, "2025-01", "2025-06", table_info="my_table"
        )
        assert "my_table" in result

    def test_unknown_table_is_not_fabricated(self):
        """未提供表名时不得声称扫描了某张具体物理表"""
        result = build_zero_finding_boundary("random", 5, "2025-01", "2025-06")
        assert "fqz_gz_jzsj_all_ql" not in result
        assert "医保结算主记录" in result

    def test_unknown_scan_range_is_not_fabricated(self):
        """未取得时间边界与扫描基数时不作声明；敏感度模拟未实际执行，不得输出其结论"""
        result = build_zero_finding_boundary("random", None, None, None)
        assert "2024-01-01" not in result
        assert "2024-12-31" not in result
        assert "扫描基数" not in result
        for fabricated in ("三档敏感度", "绝对客观真实", "100% 物理覆盖", "未采用通配符"):
            assert fabricated not in result

    def test_zero_scan_base_is_reported_as_zero(self):
        result = build_zero_finding_boundary("random", 0, "2025-01", "2025-06")
        assert "物理扫描基数为 0 行" in result


class TestThresholdFacts:
    """判定口径只披露可从本次执行 SQL 原文复核的事实"""

    def test_extracts_numeric_filters_from_where_and_having(self):
        sql = (
            "SELECT psn_no, sum(det_item_fee_sumamt) AS abnormal_value FROM t "
            "WHERE det_item_fee_sumamt > 1000.5 AND setl_time >= '2024-06-01' GROUP BY psn_no "
            "HAVING sum(det_item_fee_sumamt) >= 5000"
        )
        facts = extract_threshold_facts(sql)
        assert "det_item_fee_sumamt > 1000.5" in facts
        assert "sum(det_item_fee_sumamt) >= 5000" in facts
        assert not any("setl_time" in fact for fact in facts)  # 字符串/日期比较不属于数值判定条件

    def test_cte_filters_included_and_deduplicated(self):
        sql = (
            "WITH base AS (SELECT psn_no FROM t WHERE cnt <= 20) "
            "SELECT psn_no FROM base WHERE org_cnt >= 2 AND org_cnt >= 2"
        )
        facts = extract_threshold_facts(sql)
        assert sorted(facts) == sorted(["cnt <= 20", "org_cnt >= 2"])  # 重复条件去重，CTE 内条件一并纳入

    def test_unparsable_or_empty_sql_yields_nothing(self):
        assert extract_threshold_facts("") == []
        assert extract_threshold_facts(None) == []
        assert extract_threshold_facts("这不是 SQL @@@ [") == []

    def test_statistical_baseline_described_verbatim(self):
        sql = (
            "SELECT psn_no FROM base b JOIN (SELECT quantile(0.95)(buy_cnt) AS p95 FROM base) p ON 1 = 1 "
            "WHERE b.buy_cnt >= p.p95"
        )
        assert "`quantile(0.95)(buy_cnt)`" in describe_statistical_baseline(sql)
        assert describe_statistical_baseline("SELECT psn_no FROM t") == ""


class TestBuildPositiveFindingBoundary:
    SQL = (
        "WITH p AS (SELECT drug_code, quantile(0.95)(buy_cnt) AS p95 FROM base GROUP BY drug_code) "
        "SELECT b.psn_no, sum(b.fee) AS abnormal_value FROM base b JOIN p USING (drug_code) "
        "WHERE b.buy_cnt >= p.p95 AND b.fee > 1000 GROUP BY b.psn_no"
    )

    def test_discloses_verifiable_facts_only(self):
        block = build_positive_finding_boundary("超量开药的参保人名单", self.SQL, finding_count=57)

        assert "b.fee > 1000" in block  # 判定条件取自 SQL 原文
        assert "b.buy_cnt >= p.p95" in block
        assert "quantile(0.95)(buy_cnt)" in block  # 统计基线函数原文
        assert "**57 条**" in block
        # 以下均为修复前由模板编造的内容：未经计算的阈值数值、未经执行的敏感度模拟、无关的 ICD 编码
        for fabricated in (
            "379.42", "阈值精确值", "阈值递进模拟", "阈值下调至", "阈值设定合理",
            "I10-I15", "大额异常判定边界",
        ):
            assert fabricated not in block

    def test_no_fabricated_defaults_when_nothing_verifiable(self):
        assert build_positive_finding_boundary("random audit xyz", None, finding_count=3) == ""

    def test_code_scope_only_when_question_matches(self):
        block = build_positive_finding_boundary("ICU重症打包收费", "SELECT * FROM t", finding_count=3)
        assert "重症监护及抢救打包收费项目" in block


class TestMatchVisualization:
    def test_family_fraud_positive(self):
        result = match_visualization("家族套保团伙", finding_count=3)
        assert len(result) > 50

    def test_family_fraud_zero(self):
        result = match_visualization("家族套保团伙", finding_count=0)
        assert len(result) > 50

    def test_surgeon_workload(self):
        result = match_visualization("主刀连轴转", finding_count=0)
        assert len(result) > 50

    def test_drg_revolving(self):
        result = match_visualization("DRG分解住院出院", finding_count=0)
        assert len(result) > 50

    def test_no_match_returns_empty(self):
        assert match_visualization("wuguan wenti cha shuju", finding_count=0) == ""


class TestBuildActionableSteps:
    def test_returns_actionable_content(self):
        user_result = build_actionable_steps()
        assert "现场稽核与整改建议" in user_result
        assert "【技术侧】" not in user_result
        assert "setl_time" not in user_result
        assert len(user_result) > 80

        admin_result = build_actionable_steps(include_internal_metadata=True)
        assert "Actionable" in admin_result
        assert "【技术侧】" in admin_result
