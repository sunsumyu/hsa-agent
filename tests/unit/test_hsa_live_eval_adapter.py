"""
tests/unit/test_hsa_live_eval_adapter.py
========================================
TDD 单元测试：验证 HSA live 评测适配器对 `raw_data` 多形态解析与 `ToolCallTrace` 遥测映射。
"""

import pytest

from domains.hsa.plugin import _build_live_tool_traces, _extract_live_eval_totals


@pytest.mark.unit
def test_extract_live_eval_totals_handles_json_list_and_prefixed_json():
    raw_list = [{"c": 205, "total_amount": 4990.14}]
    cnt, amt = _extract_live_eval_totals(raw_list, sql="SELECT count(*) AS c, sum(det_item_fee_sumamt) AS total_amount FROM fqz_fymx_test")
    assert cnt == 205
    assert amt == 4990.14

    prefixed = '✅ 查询成功 (耗时 12ms，返回 1 行):\n[{"record_count": 78, "sum_medfee": 3367.39}]'
    cnt2, amt2 = _extract_live_eval_totals(prefixed, sql="SELECT count(*) AS record_count, sum(det_item_fee_sumamt) AS sum_medfee FROM fqz_fymx_test")
    assert cnt2 == 78
    assert amt2 == 3367.39


@pytest.mark.unit
def test_extract_live_eval_totals_handles_markdown_table():
    md_raw = (
        "查询结果如下：\n"
        "| record_count | total_medfee |\n"
        "| --- | --- |\n"
        "| 62 | 3896.31 |\n"
    )
    cnt, amt = _extract_live_eval_totals(md_raw, sql="SELECT count(*) AS record_count, sum(medfee_sumamt) AS total_medfee FROM fqz_fymx_test")
    assert cnt == 62
    assert amt == 3896.31


@pytest.mark.unit
def test_extract_live_eval_totals_handles_empty_or_error_text():
    assert _extract_live_eval_totals("", sql=None) == (None, 0.0)
    assert _extract_live_eval_totals("查询失败: Syntax error", sql=None) == (None, 0.0)


@pytest.mark.unit
def test_build_live_tool_traces_maps_first_pass_and_healed_states():
    first_pass = _build_live_tool_traces({
        "sql_query": "SELECT 1",
        "sql_history": ["SELECT 0", "SELECT 1"],
        "retry_count": 0,
        "sql_validated": True,
        "error_log": None,
    })
    assert len(first_pass) == 1
    assert first_pass[0].first_attempt_succeeded is True
    assert first_pass[0].final_succeeded is True
    assert first_pass[0].healed is False

    healed = _build_live_tool_traces({
        "sql_query": "SELECT 2",
        "sql_history": ["SELECT bad", "SELECT 2"],
        "retry_count": 1,
        "sql_validated": True,
        "error_log": None,
    })
    assert len(healed) == 1
    assert healed[0].first_attempt_succeeded is False
    assert healed[0].final_succeeded is True
    assert healed[0].healed is True


@pytest.mark.unit
def test_structured_totals_ssot_guard_and_single_quote_dict_parsing():
    from app.core.state_governance import guard_state_patch

    single_quote_raw = "{'status': 'SUCCESS', 'data': [{'record_count': 205, 'total_item_fee_amt': 4990.14}]}"
    cnt, amt = _extract_live_eval_totals(single_quote_raw, sql="SELECT count(*) AS record_count, sum(det_item_fee_sumamt) AS total_item_fee_amt FROM fqz_fymx_test")
    assert cnt == 205
    assert amt == 4990.14

    sqlexec_patch = guard_state_patch("SQLEXEC", {"structured_totals": {"record_count": 205, "total_amount": 4990.14}})
    assert sqlexec_patch["structured_totals"]["total_amount"] == 4990.14

    reporter_patch = guard_state_patch("REPORTER", {"structured_totals": {"record_count": 0, "total_amount": 0.0}})
    assert "structured_totals" not in reporter_patch


@pytest.mark.unit
def test_tool_evidence_extractor_preserves_full_totals_across_raw_data_truncation():
    from app.core.tool_engine.tool_evidence_extractor import ToolEvidenceExtractor

    rows = [{"org_name": f"医院_{i}", "detail_cnt": 1, "total_amt": 100.0} for i in range(60)]
    tool_call = {"id": "tc_1", "name": "execute_audit_sql", "args": {"sql": "SELECT org_name, count(*) AS detail_cnt, sum(amt) AS total_amt FROM t GROUP BY org_name"}}
    tool_result = {
        "status": "SUCCESS",
        "data": rows,
        "sql_logic": tool_call["args"]["sql"],
        "full_totals": {"record_count": 60, "total_amount": 6000.0},
    }

    extractor = ToolEvidenceExtractor(max_chars=400)
    processed = extractor.process([(tool_call, tool_result)], {})
    assert len(processed["raw_data"]) <= 600
    assert processed["structured_totals"] == {"record_count": 60, "total_amount": 6000.0}
