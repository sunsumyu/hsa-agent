"""
tests/unit/reporting/test_findings_section_builder_red.py
=========================================================
[SPEC-227 / Matt Pocock Deep Module] 报告核查数据发现与表格排版深模块测试 (红灯先行)
"""

import pytest
from domains.hsa.reporting.findings_section_builder import build_findings_section


def test_build_findings_section_restricted():
    """测试受限执行场景下的防御提示"""
    res = build_findings_section(
        raw_data=[],
        total_amount=0.0,
        finding_count=0,
        is_restricted=True,
    )
    assert "## 三、核查数据发现" in res
    assert "尚无法判定是否存在违规" in res
    # 受限时不得输出“0 条 / ¥0.00”，避免被误读为合规
    assert "0 条" not in res
    assert "¥0.00" not in res


def test_build_findings_section_empty_data():
    """测试正常无异常记录场景"""
    res = build_findings_section(
        raw_data=[],
        total_amount=0.0,
        finding_count=0,
        is_restricted=False,
    )
    assert "在当前核查口径下，未检出符合条件的异常记录。" in res


def test_build_findings_section_markdown_table_and_desensitization():
    """测试标准 Markdown 表格排版与敏感字段过滤脱敏"""
    raw_data = [
        {"psn_no": "P01", "phone": "13800138000", "fee": 120.50, "hospital": "测试三甲医院"},
        {"psn_no": "P02", "phone": "13900139000", "fee": 300.00, "hospital": "测试二甲医院"},
    ]
    res = build_findings_section(
        raw_data=raw_data,
        total_amount=420.50,
        finding_count=2,
        is_restricted=False,
        max_evidence_rows=10,
        sensitive_fields={"phone"},
    )
    assert "| 参保人编号 | 涉及金额 | 医疗机构 |" in res
    # 敏感字段与英文物理列名不得直接暴露给普通用户
    for leaked in ("psn_no", "fee", "hospital", "phone", "13800138000"):
        assert leaked not in res
    assert "¥120.50" in res
    assert "¥420.50" in res

    # 管理员视图保留原始物理列名用于排查
    admin_res = build_findings_section(
        raw_data=raw_data,
        total_amount=420.50,
        finding_count=2,
        is_restricted=False,
        max_evidence_rows=10,
        sensitive_fields={"phone"},
        include_internal_metadata=True,
    )
    assert "| psn_no | fee | hospital |" in admin_res


def test_build_findings_section_all_sensitive_fallback():
    """测试当全量字段均为敏感字段时表头保留且单元格脱敏为 ***"""
    raw_data = [{"phone": "13800138000"}]
    res = build_findings_section(
        raw_data=raw_data,
        total_amount=0.0,
        finding_count=1,
        sensitive_fields={"phone"},
    )
    assert "| 业务指标 |" in res
    assert "phone" not in res
    assert "***" in res
    assert "13800138000" not in res


def test_build_findings_section_list_format_preference():
    """测试用户偏好 LIST 无序列表格式输出（默认映射为中文业务列名）"""
    raw_data = [
        {"psn_no": "P01", "fee": 100.0, "hospital": "仁济医院"}
    ]
    res = build_findings_section(
        raw_data=raw_data,
        total_amount=100.0,
        finding_count=1,
        format_preference="LIST",
    )
    assert "- 序号 1：" in res
    assert "**参保人编号**: P01" in res
    assert "psn_no" not in res


def test_build_findings_section_footer_counts_undisplayed_rows():
    """页脚「其余 N 条」按未展示的证据行数计算；聚合结果中 finding_count 是各行计数之和，不等于行数"""
    raw_data = [{"psn_no": f"P{i:02d}", "buy_cnt": i} for i in range(1, 13)]  # 12 行证据
    res = build_findings_section(
        raw_data=raw_data,
        total_amount=100.0,
        finding_count=78,  # Σ buy_cnt
        max_evidence_rows=10,
    )

    assert "仅展示前 10 条，其余 2 条已固化至证据库" in res
    assert "其余 68 条" not in res


def test_build_findings_section_footer_absent_when_all_rows_shown():
    res = build_findings_section(
        raw_data=[{"psn_no": "P01", "fee": 100.0}],
        total_amount=100.0,
        finding_count=50,
        max_evidence_rows=10,
    )
    assert "已固化至证据库" not in res
