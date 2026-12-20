"""
tests/unit/core/rag/test_law_metadata_guard.py
==============================================
TDD 验证法律 RAG 时空版本与部门法守卫：
- source 规范法名与版本日期解析
- 离线元数据台账构建（多版本去旧 + 废止法条标记 + 部门法与效力层级）
- 查询部门法轻路由、切点时效过滤（含空兜底）与软加权精排
"""

from __future__ import annotations

import pytest

from app.core.memory.base import MemoryItem
from app.core.rag.law_metadata_guard import (
    apply_legal_branch_rerank_adjustment,
    build_law_registry_meta,
    filter_active_legal_hits,
    infer_query_legal_branch,
    load_or_build_law_registry_meta,
    parse_source_identity,
)


@pytest.mark.unit
def test_parse_source_identity_extracts_canonical_name_and_iso_date():
    canon, dt = parse_source_identity("中华人民共和国民事诉讼法_20230901_ff8081818a21e6c3018a5111e5d323e9")
    assert canon == "中华人民共和国民事诉讼法"
    assert dt == "2023-09-01"

    canon2, dt2 = parse_source_identity("测试未带日期后缀文档")
    assert canon2 == "测试未带日期后缀文档"
    assert dt2 is None

    canon3, dt3 = parse_source_identity("无效日期_20239999_abcdef12")
    assert canon3 == "无效日期_20239999_abcdef12"
    assert dt3 is None

    canon4, dt4 = parse_source_identity("法律/中华人民共和国合同法_19990315_2c909fdd678bf17901678bf6053a0217.pdf")
    assert canon4 == "中华人民共和国合同法"
    assert dt4 == "1999-03-15"


@pytest.mark.unit
def test_build_law_registry_meta_marks_versions_abolished_branches_and_persists(tmp_path):
    records = [
        {
            "source": "中华人民共和国民事诉讼法_20170627_aaa111",
            "category": "法律",
            "doc_domain": "通用",
        },
        {
            "source": "中华人民共和国民事诉讼法_20230901_bbb222",
            "category": "法律",
            "doc_domain": "通用",
        },
        {
            "source": "中华人民共和国合同法_19990315_ccc333",
            "category": "法律",
            "doc_domain": "民商合同",
        },
        {
            "source": "最高人民法院关于适用《中华人民共和国行政诉讼法》的解释_20180206_ddd444",
            "category": "司法解释",
            "doc_domain": "通用",
        },
        {
            "source": "中华人民共和国劳动合同法_20121228_eee555",
            "category": "法律",
            "doc_domain": "通用",
        },
        {
            "source": "最高人民法院予以废止的2000年底以前发布的有关司法解释目录_20020101_fff666",
            "category": "司法解释",
            "doc_domain": "通用",
        },
    ]

    meta = build_law_registry_meta(records)

    old_cpl = meta["中华人民共和国民事诉讼法_20170627_aaa111"]
    assert old_cpl["is_active"] is False
    assert old_cpl["superseded_by"] == "中华人民共和国民事诉讼法_20230901_bbb222"
    assert old_cpl["legal_branch"] == "civil_procedure"
    assert old_cpl["hierarchy_level"] == 2

    new_cpl = meta["中华人民共和国民事诉讼法_20230901_bbb222"]
    assert new_cpl["is_active"] is True
    assert new_cpl["superseded_by"] is None
    assert new_cpl["legal_branch"] == "civil_procedure"

    contract_law = meta["中华人民共和国合同法_19990315_ccc333"]
    assert contract_law["is_active"] is False
    assert contract_law["abolished_date"] == "2021-01-01"
    assert "民法典" in contract_law["superseded_by"]
    assert contract_law["legal_branch"] == "civil"

    admin_proc = meta["最高人民法院关于适用《中华人民共和国行政诉讼法》的解释_20180206_ddd444"]
    assert admin_proc["is_active"] is True
    assert admin_proc["legal_branch"] == "admin_procedure"
    assert admin_proc["hierarchy_level"] == 3

    labor = meta["中华人民共和国劳动合同法_20121228_eee555"]
    assert labor["legal_branch"] == "labor"

    repeal_dir = meta["最高人民法院予以废止的2000年底以前发布的有关司法解释目录_20020101_fff666"]
    assert repeal_dir["is_active"] is False

    # 随民法典同步废止的旧司法解释也应标为失效
    extra_meta = build_law_registry_meta([
        {"source": "司法解释/最高人民法院关于适用《中华人民共和国担保法》若干问题的解释_20001208_111.pdf", "category": "司法解释"},
        {"source": "最高人民法院关于适用《中华人民共和国婚姻法》若干问题的解释（三）_20110809_222", "category": "司法解释"},
    ])
    assert extra_meta["司法解释/最高人民法院关于适用《中华人民共和国担保法》若干问题的解释_20001208_111.pdf"]["is_active"] is False
    assert extra_meta["最高人民法院关于适用《中华人民共和国婚姻法》若干问题的解释（三）_20110809_222"]["is_active"] is False

    meta_path = tmp_path / "law_registry_meta.json"
    loaded = load_or_build_law_registry_meta(meta_path, records=records)
    assert meta_path.exists()
    assert loaded == meta
    # Cache hit even without records
    reloaded = load_or_build_law_registry_meta(meta_path)
    assert reloaded == meta


@pytest.mark.unit
def test_infer_query_legal_branch_routes_clear_domains_and_returns_none_on_ambiguity():
    assert infer_query_legal_branch("法院判完了对方还是不还钱，申请强制执行的期限是多久？") == "civil_procedure"
    assert infer_query_legal_branch("行政处罚决定不服提起行政诉讼的期限是多少？") == "admin_procedure"
    assert infer_query_legal_branch("试用期最长几个月，未签劳动合同双倍工资怎么算？") == "labor"
    assert infer_query_legal_branch("朋友借钱借条没写还款期限，利息上限是多少？") == "civil"
    assert infer_query_legal_branch("故意伤害罪刑事案件怎么量刑？") == "criminal"
    assert infer_query_legal_branch("中华人民共和国基本原则有哪些？") is None


@pytest.mark.unit
def test_filter_active_legal_hits_handles_current_historical_and_empty_fallback():
    records = [
        {"source": "中华人民共和国合同法_19990315_aaa1", "category": "法律"},
        {"source": "中华人民共和国民法典_20200528_bbb2", "category": "法律"},
        {"source": "中华人民共和国民事诉讼法_20170627_ccc3", "category": "法律"},
        {"source": "中华人民共和国民事诉讼法_20230901_ddd4", "category": "法律"},
    ]
    reg = build_law_registry_meta(records)
    hits = [
        MemoryItem(content="旧合同法", memory_type="semantic", score=0.95, metadata={"source": "中华人民共和国合同法_19990315_aaa1"}),
        MemoryItem(content="现行民法典", memory_type="semantic", score=0.80, metadata={"source": "中华人民共和国民法典_20200528_bbb2"}),
        {"text": "旧民诉", "score": 0.90, "metadata": {"source": "中华人民共和国民事诉讼法_20170627_ccc3"}},
        {"text": "新民诉", "score": 0.85, "metadata": {"source": "中华人民共和国民事诉讼法_20230901_ddd4"}},
    ]

    # 默认现行有效：踢掉《合同法_1999》和《民诉法_2017》
    active_only = filter_active_legal_hits(hits, reg)
    active_sources = [
        (h.metadata["source"] if isinstance(h, MemoryItem) else h["metadata"]["source"])
        for h in active_only
    ]
    assert active_sources == [
        "中华人民共和国民法典_20200528_bbb2",
        "中华人民共和国民事诉讼法_20230901_ddd4",
    ]

    # 历史回溯 2018-05-01：《合同法》尚未废止，且《民诉法》应为 2017 版而非 2023 版
    hist = filter_active_legal_hits(hits, reg, as_of_date="2018-05-01")
    hist_sources = [
        (h.metadata["source"] if isinstance(h, MemoryItem) else h["metadata"]["source"])
        for h in hist
    ]
    assert hist_sources == [
        "中华人民共和国合同法_19990315_aaa1",
        "中华人民共和国民事诉讼法_20170627_ccc3",
    ]

    # 全灭时安全兜底不置空
    all_dead = [MemoryItem(content="旧合同法", memory_type="semantic", score=0.9, metadata={"source": "中华人民共和国合同法_19990315_aaa1"})]
    assert len(filter_active_legal_hits(all_dead, reg)) == 1

    # 粗排前置部门法过滤：民事上诉提问提前踢出行政诉讼法，全冲突时兜底保留
    branch_reg = build_law_registry_meta([
        {"source": "法律/中华人民共和国行政诉讼法_20170627_a1.pdf", "category": "法律"},
        {"source": "法律/中华人民共和国民事诉讼法_20230901_b2.pdf", "category": "法律"},
    ])
    mixed = [
        MemoryItem(content="行政诉讼上诉", memory_type="semantic", score=0.95, metadata={"source": "法律/中华人民共和国行政诉讼法_20170627_a1.pdf"}),
        MemoryItem(content="民事诉讼上诉", memory_type="semantic", score=0.70, metadata={"source": "法律/中华人民共和国民事诉讼法_20230901_b2.pdf"}),
    ]
    pre_filtered = filter_active_legal_hits(mixed, branch_reg, query="对一审民事判决不服，要在收到判决书多久内提起上诉？")
    assert [h.metadata["source"] for h in pre_filtered] == ["法律/中华人民共和国民事诉讼法_20230901_b2.pdf"]
    # 全部为冲突部门法时安全兜底不置空
    only_conflict = [mixed[0]]
    assert len(filter_active_legal_hits(only_conflict, branch_reg, query="对一审民事判决不服，要在收到判决书多久内提起上诉？")) == 1


@pytest.mark.unit
def test_apply_legal_branch_rerank_adjustment_demotes_cross_branch_noise():
    records = [
        {
            "source": "最高人民法院关于适用《中华人民共和国行政诉讼法》的解释_20180206_aaa1",
            "category": "司法解释",
        },
        {
            "source": "中华人民共和国民事诉讼法_20230901_bbb2",
            "category": "法律",
        },
    ]
    reg = build_law_registry_meta(records)
    hits = [
        MemoryItem(
            content="行政诉讼执行条款",
            memory_type="semantic",
            score=0.89,
            metadata={
                "source": "最高人民法院关于适用《中华人民共和国行政诉讼法》的解释_20180206_aaa1",
                "rerank_score": 0.89,
            },
        ),
        MemoryItem(
            content="申请执行的期间为二年。",
            memory_type="semantic",
            score=0.78,
            metadata={
                "source": "中华人民共和国民事诉讼法_20230901_bbb2",
                "rerank_score": 0.78,
            },
        ),
    ]
    adjusted = apply_legal_branch_rerank_adjustment(
        hits,
        "法院判完了对方还是不还钱，申请强制执行的期限是多久？",
        reg,
    )
    assert adjusted[0].metadata["source"] == "中华人民共和国民事诉讼法_20230901_bbb2"
    assert adjusted[0].metadata["legal_branch"] == "civil_procedure"
    assert adjusted[0].metadata["branch_adjusted_score"] > adjusted[1].metadata["branch_adjusted_score"]

    # 效力层级 + 批复降权：同部门法下母法（法律）应压过得分相近的窄口径《批复》
    hier_reg = build_law_registry_meta([
        {"source": "最高人民法院关于已承担保证责任的保证人向其他保证人行使追偿权问题的批复_20021123_111", "category": "司法解释"},
        {"source": "中华人民共和国民法典_20200528_222", "category": "法律"},
    ])
    hier_hits = [
        MemoryItem(
            content="追偿权批复",
            memory_type="semantic",
            score=0.86,
            metadata={"source": "最高人民法院关于已承担保证责任的保证人向其他保证人行使追偿权问题的批复_20021123_111", "rerank_score": 0.86},
        ),
        MemoryItem(
            content="民法典保证方式",
            memory_type="semantic",
            score=0.80,
            metadata={"source": "中华人民共和国民法典_20200528_222", "rerank_score": 0.80},
        ),
    ]
    hier_adjusted = apply_legal_branch_rerank_adjustment(hier_hits, "保证合同没有约定保证方式按什么算？", hier_reg)
    assert hier_adjusted[0].metadata["source"] == "中华人民共和国民法典_20200528_222"


@pytest.mark.unit
def test_stem_lookup_and_explicit_cited_law_boost():
    """台账键带目录前缀与 .pdf 后缀时，切块 bare stem 也能命中；显式《法名》精确匹配应优先于相近法规。"""
    reg = build_law_registry_meta([
        {"source": "法律/中华人民共和国劳动法_20181229_aaa.pdf", "category": "法律"},
        {"source": "法律/中华人民共和国劳动合同法_20121228_bbb.pdf", "category": "法律"},
    ])
    hits = [
        MemoryItem(
            content="劳动法相关条文",
            memory_type="semantic",
            score=0.90,
            metadata={"source": "中华人民共和国劳动法_20181229_aaa", "rerank_score": 0.90},
        ),
        MemoryItem(
            content="第八十二条 未订立书面劳动合同的二倍工资",
            memory_type="semantic",
            score=0.75,
            metadata={"source": "中华人民共和国劳动合同法_20121228_bbb", "rerank_score": 0.75},
        ),
    ]
    adjusted = apply_legal_branch_rerank_adjustment(
        hits, "《中华人民共和国劳动合同法》第八十二条未订立书面劳动合同怎么赔？", reg
    )
    assert adjusted[0].metadata["source"] == "中华人民共和国劳动合同法_20121228_bbb"
