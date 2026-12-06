"""
tests/unit/guardrails/test_intent_coverage_guard.py
====================================================
红灯测试：结果集对提问诉求的确定性覆盖校验 (Intent Coverage Guard)

回归背景：Coder 按「两阶段基线探测」先跑出按药品分组的 P95 基线表，该结果集不含任何金额列
与参保人列，却被路由当作最终证据锁定出图，报告因此出现「涉及金额 ¥0.00」与被误当成条数的
分位数求和 (123 条)。本文件用真实提问与真实第一阶段 SQL 固化该缺陷的拦截契约。
"""

import pytest

from app.core.guardrails.intent_coverage_guard import (
    EVIDENCE_DEFERRAL_KEY,
    MAX_INTENT_DEFERRALS_PER_TURN,
    build_deferral_hint,
    can_defer_evidence,
    detect_unanswered_intent,
    has_duplicate_sql,
    is_unresolved_deferral,
    next_deferral_state,
    resolve_deferral_hint,
)

# 2026-12-05 线上真实 Case：Coder 第一阶段按「参保人 × 药品」聚合后计算各药品 P95 基线
BASELINE_SQL = (
    "WITH base AS (SELECT TRIM(psn_no) AS psn_no, TRIM(hilist_code) AS drug_code, "
    "any(TRIM(hilist_name)) AS drug_name, count(*) AS buy_cnt, "
    "countDistinct(TRIM(fixmedins_code)) AS org_cnt, sum(cnt) AS total_qty, "
    "sum(det_item_fee_sumamt) AS total_fee, min(setl_time) AS first_time, max(setl_time) AS last_time, "
    "dateDiff('day', min(setl_time), max(setl_time)) AS span_days "
    "FROM fqz_fymx_test WHERE TRIM(hilist_code) <> '' GROUP BY psn_no, drug_code) "
    "SELECT drug_code, any(drug_name) AS drug_name, count(*) AS psn_drug_pairs, "
    "quantile(0.95)(buy_cnt) AS p95_buy_cnt, quantile(0.95)(total_qty) AS p95_total_qty, "
    "quantile(0.95)(CASE WHEN span_days > 0 THEN total_qty / span_days ELSE total_qty END) AS p95_daily_qty "
    "FROM base GROUP BY drug_code HAVING psn_drug_pairs >= 5 ORDER BY psn_drug_pairs DESC LIMIT 50"
)
BASELINE_ROW = {
    "drug_code": "ZD01BAY0318010102251",
    "drug_name": "益母草颗粒",
    "psn_drug_pairs": 460,
    "p95_buy_cnt": 3.0,
    "p95_total_qty": 20.0,
    "p95_daily_qty": 20.0,
}
QUESTION = (
    "帮我筛一下短期内在多家不同定点医院或药店高频反复开取同一种慢病药、"
    "累计购药量明显超出常规用药周期的参保人名单，按涉案总金额从高到低排前 10，"
    "把涉及的机构数、购药频次和基金支付金额列出来。"
)
AMOUNT, PERSON, ORG = "「金额」列", "「参保人」主体列", "「机构」主体列"


class TestDetectUnansweredIntent:
    """提问诉求 vs 结果列的确定性判定"""

    def test_real_stage_one_baseline_is_flagged(self):
        """真实回归：第一阶段基线表既无金额列也无参保人列，必须被判定为未回答提问"""
        assert detect_unanswered_intent(QUESTION, BASELINE_SQL, [BASELINE_ROW]) == (AMOUNT, PERSON)

    def test_rewritten_proposition_without_roster_word_still_requires_amount(self):
        """意图重写会抹掉「名单」一词，但金额诉求仍须被结果集覆盖"""
        rewritten = (
            "筛查在短期内于多家不同定点医院或药店高频反复开取同一种慢病药的参保人，"
            "按涉案总金额从高到低排序取前10名。"
        )
        assert detect_unanswered_intent(rewritten, BASELINE_SQL, [BASELINE_ROW]) == (AMOUNT,)

    @pytest.mark.parametrize(
        "sql, rows",
        [
            (
                "SELECT psn_no, buy_cnt, org_cnt, total_fee FROM base ORDER BY total_fee DESC LIMIT 10",
                [{"psn_no": "P1", "buy_cnt": 12, "org_cnt": 3, "total_fee": 880.5}],
            ),
            (
                # 匿名金额列：仅凭列名无法识别，须穿透派生表别名
                "SELECT psn_no, abnormal_value FROM "
                "(SELECT psn_no, sum(det_item_fee_sumamt) AS abnormal_value FROM t GROUP BY psn_no)",
                [{"psn_no": "P1", "abnormal_value": 880.5}],
            ),
            (
                # 匿名主体列：须穿透 CTE 别名
                "WITH x AS (SELECT trim(psn_no) AS pid, sum(det_item_fee_sumamt) AS total_fee FROM t GROUP BY psn_no) "
                "SELECT pid, total_fee FROM x",
                [{"pid": "P1", "total_fee": 880.5}],
            ),
            (
                # 基线与筛查合并在同一条 SQL 的两阶段写法
                "WITH base AS (SELECT psn_no, hilist_code AS drug_code, count(*) AS buy_cnt, "
                "sum(det_item_fee_sumamt) AS total_fee FROM f GROUP BY psn_no, drug_code), "
                "p AS (SELECT drug_code, quantile(0.95)(buy_cnt) AS p95 FROM base GROUP BY drug_code) "
                "SELECT b.psn_no, b.buy_cnt, b.total_fee FROM base b JOIN p ON b.drug_code = p.drug_code "
                "WHERE b.buy_cnt >= p.p95 ORDER BY b.total_fee DESC LIMIT 10",
                [{"psn_no": "P1", "buy_cnt": 12, "total_fee": 880.5}],
            ),
        ],
    )
    def test_final_results_answering_the_question_pass(self, sql, rows):
        assert detect_unanswered_intent(QUESTION, sql, rows) == ()

    def test_question_without_explicit_asks_is_never_flagged(self):
        """提问只关心基线本身时，基线表就是最终答案"""
        assert detect_unanswered_intent("各药品的购药频次 P95 基线是多少", BASELINE_SQL, [BASELINE_ROW]) == ()

    def test_amount_used_as_filter_threshold_is_not_an_output_ask(self):
        """「金额超过 X」是筛选条件，结果只回笔数不算答非所问"""
        sql = "SELECT count(*) AS cnt FROM t WHERE det_item_fee_sumamt > 10000"
        assert detect_unanswered_intent("统计金额超过 1 万元的结算笔数", sql, [{"cnt": 7}]) == ()

    @pytest.mark.parametrize(
        "question, sql, rows",
        [
            (QUESTION, BASELINE_SQL, []),  # 空结果：零发现是合法事实
            (QUESTION, "SELECT * FROM t LIMIT 10", [{"a": 1}]),  # 输出列无法静态确定
            (QUESTION, "SELECT t.* FROM t LIMIT 10", [{"a": 1}]),
            (QUESTION, "这不是 SQL @@@ [", [BASELINE_ROW]),  # 解析失败一律放行
            ("", BASELINE_SQL, [BASELINE_ROW]),  # 无提问
            (QUESTION, BASELINE_SQL, ["psn_1001"]),  # 非结构化数据
        ],
    )
    def test_unknowable_shapes_always_pass(self, question, sql, rows):
        assert detect_unanswered_intent(question, sql, rows) == ()

    def test_roster_requires_identity_column_not_count(self):
        sql = "SELECT count(*) AS org_cnt FROM t"
        assert detect_unanswered_intent("哪些医院存在超量开药？", sql, [{"org_cnt": 10}]) == (ORG,)
        answered = "SELECT fixmedins_code, sum(det_item_fee_sumamt) AS fee FROM t GROUP BY fixmedins_code"
        assert detect_unanswered_intent("哪些医院存在超量开药？", answered, [{"fixmedins_code": "H1", "fee": 10.0}]) == ()

    def test_aggregate_of_subject_is_not_identity(self):
        """any(psn_no) / count(DISTINCT psn_no) 是主体的度量，不是主体名单"""
        sql = "SELECT any(psn_no) AS pid, count(*) AS n FROM t"
        assert detect_unanswered_intent("高频购药的参保人名单", sql, [{"pid": "P1", "n": 5}]) == (PERSON,)

    def test_count_star_is_not_treated_as_select_star(self):
        """count(*) 内部的星号不能让门禁误以为输出列不可确定而放行"""
        sql = "SELECT count(*) AS n FROM t"
        assert detect_unanswered_intent("哪些医院存在超量开药？", sql, [{"n": 10}]) == (ORG,)


class TestDeferralState:
    """推迟采纳状态机与回注提示"""

    def test_hint_names_missing_facets_and_asks_to_continue(self):
        hint = build_deferral_hint((AMOUNT, PERSON))
        assert "「金额」列、「参保人」主体列" in hint
        assert "不作为最终取证证据" in hint
        assert "最终 SELECT" in hint

    def test_next_state_accumulates_count_within_turn(self):
        first = next_deferral_state({}, (AMOUNT,))
        second = next_deferral_state(first, (AMOUNT, PERSON))
        assert first["count"] == 1
        assert second["count"] == 2
        assert second["missing"] == [AMOUNT, PERSON]

    def test_can_defer_only_while_loop_can_run_again(self):
        fresh = {"retry_count": 0, "sql_history": ["SELECT psn_no FROM t"]}
        assert can_defer_evidence(fresh) is True
        exhausted = {"metadata": {EVIDENCE_DEFERRAL_KEY: {"count": MAX_INTENT_DEFERRALS_PER_TURN}}}
        assert can_defer_evidence(exhausted) is False
        assert can_defer_evidence({"retry_count": 1}) is False  # 重试预算已耗尽，推迟后无法再跑一轮
        assert can_defer_evidence({"sql_history": ["SELECT 1", "SELECT 1"]}) is False  # 复读机，本轮会烧掉重试预算
        assert can_defer_evidence(None) is False

    def test_unresolved_deferral_requires_evidence_to_clear(self):
        state = {"metadata": {EVIDENCE_DEFERRAL_KEY: {"count": 1, "hint": "x"}}}
        assert is_unresolved_deferral(state, []) is True
        assert is_unresolved_deferral(state, [{"psn_no": "P1"}]) is False
        assert is_unresolved_deferral({"metadata": {}}, []) is False

    def test_resolve_hint(self):
        assert resolve_deferral_hint({EVIDENCE_DEFERRAL_KEY: {"hint": "继续"}}) == "继续"
        assert resolve_deferral_hint({EVIDENCE_DEFERRAL_KEY: None}) is None
        assert resolve_deferral_hint(None) is None

    def test_has_duplicate_sql(self):
        assert has_duplicate_sql(["SELECT a", "SELECT a ", "SELECT b"]) is True
        assert has_duplicate_sql(["SELECT a", "SELECT b"]) is False
        assert has_duplicate_sql([]) is False
