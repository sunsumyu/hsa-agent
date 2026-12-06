"""
tests/unit/reporting/test_scope_section_builder_red.py
======================================================
[SPEC-227 / Matt Pocock Deep Module] 报告核查口径与技术实现生成深模块测试 (红灯先行)
"""

import pytest
from domains.hsa.reporting.scope_section_builder import build_scope_section


def test_build_scope_section_restricted():
    """受限核查：对用户只披露“未完成”，不暴露内部拦截细节与伪 SQL 留痕块"""
    scope_text = build_scope_section(
        sql="SELECT * FROM fqz_fymx_test",
        table_info="fqz_fymx_test",
        trace=[],
        methodology="滚动 90 天窗口，同一药品 ≥6 次",
        is_restricted=True,
    )
    assert "核查未完成" in scope_text
    assert "草案，尚未经数据验证" in scope_text
    assert "滚动 90 天窗口" not in scope_text
    for leaked in ("未物理执行", "风控规则拦截", "意图校验", "SQL 固化留痕", "```sql", "SELECT * FROM"):
        assert leaked not in scope_text, f"受限报告泄露了内部细节: {leaked}"

    admin_scope = build_scope_section(
        sql="SELECT * FROM fqz_fymx_test",
        table_info="fqz_fymx_test",
        trace=[],
        methodology="滚动 90 天窗口，同一药品 ≥6 次",
        is_restricted=True,
        include_internal_metadata=True,
    )
    assert "滚动 90 天窗口" in admin_scope


def test_build_scope_section_user_view_hides_sql_and_physical_tables():
    """默认用户视图不暴露物理表名、临时侧载表名、SQL 代码块与执行轨迹。"""
    semantic_align = {
        "rewritten_question": "排查男性妇科结算",
        "disease_keywords": ["子宫内膜炎"],
        "aligned_codes": ["N71.0"],
        "hospital_levels": ["三级乙等"],
        "temp_table": "tmp_hosp_level",
    }
    scope_text = build_scope_section(
        sql="SELECT * FROM fqz_fymx_test WHERE gend = '1'",
        table_info="fqz_fymx_test",
        trace=["PLAN: 规划完成", "SQL: 执行对碰", "VALIDATE: 通过"],
        methodology="基于限定性别的排他核查",
        semantic_alignment=semantic_align,
    )
    assert "## 二、核查口径与技术实现" in scope_text
    assert "医疗费用明细" in scope_text
    assert "排查男性妇科结算" in scope_text
    for leaked in ("fqz_fymx_test", "tmp_hosp_level", "```sql", "SELECT * FROM", "SQL 固化留痕", "核心执行轨迹", "基于限定性别的排他核查"):
        assert leaked not in scope_text, f"默认用户视图泄露内部细节: {leaked}"


def test_build_scope_section_with_semantic_alignment():
    """管理员视图（include_internal_metadata=True）保留白盒语义靶向映射与技术溯源。"""
    semantic_align = {
        "rewritten_question": "排查男性妇科结算",
        "disease_keywords": ["子宫内膜炎"],
        "aligned_codes": ["N71.0"],
        "hospital_levels": ["三级乙等"],
        "temp_table": "tmp_hosp_level",
    }
    scope_text = build_scope_section(
        sql="SELECT * FROM fqz_fymx_test WHERE gend = '1'",
        table_info="fqz_fymx_test",
        trace=["PLAN: 规划完成", "SQL: 执行对碰", "VALIDATE: 通过"],
        methodology="基于限定性别的排他核查",
        semantic_alignment=semantic_align,
        include_internal_metadata=True,
    )
    assert "## 二、核查口径与技术实现" in scope_text
    assert "语义靶向映射 (Semantic Anchor Mapping)" in scope_text
    assert "子宫内膜炎" in scope_text
    assert "N71.0" in scope_text
    assert "tmp_hosp_level" in scope_text
    assert "基于限定性别的排他核查" in scope_text


def test_build_scope_section_synthetic_probe_fallback():
    """管理员视图在缺失显式 SQL 时，根据问题特征合成 SQL 探针。"""
    scope_dental = build_scope_section(
        sql=None,
        table_info=None,
        trace=[],
        user_question="排查同一颗牙齿重复拔牙骗保行为",
        include_internal_metadata=True,
    )
    assert "拔牙" in scope_dental or "K02" in scope_dental

    scope_surgery = build_scope_section(
        sql=None,
        table_info=None,
        trace=[],
        user_question="审查主刀医师单日手术时长是否超过物理极限",
        include_internal_metadata=True,
    )
    assert "手术" in scope_surgery or "麻醉" in scope_surgery
