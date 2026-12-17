"""
tests/unit/core/rag/test_rag_pdf_adapter.py
===========================================
验证 rag_fusion_ranker 对 dict / MemoryItem 的统一兼容，以及 RagPdfIndexAdapter
与 RAGTool.search_knowledge_expanded(semantic_backend=...) 的端到端契约（零网络/零 IO）。
"""

from __future__ import annotations

import pytest

from app.core.memory.base import MemoryItem
from app.core.rag.rag_fusion_ranker import (
    _apply_rerank_results,
    bm25_rank_hits,
    bm25_search_corpus,
    deduplicate_and_rank_hits,
    render_rag_report,
    rrf_fuse_ranked_lists,
)
from app.core.rag.rag_pdf_adapter import RagPdfIndexAdapter, rag_pdf_hit_to_memory_item
from app.core.rag.tool import RAGTool


def _make_dict_hit(idx: int, text: str, score: float = 0.8, source: str = "法律/测试法.pdf"):
    return {
        "text": text,
        "score": score,
        "metadata": {
            "chunk_id": f"{source}_c{idx}",
            "source": source,
            "page_num": idx + 1,
            "hierarchy_path": f"测试法 > 第一章 > 第{idx + 1}条",
            "doc_title": "测试法",
            "category": "法律",
        },
    }


class _FakeRetriever:
    """内存假 Retriever，模拟 rag-pdf-project 的 dict 返回契约。"""

    def __init__(self, semantic_hits, text_hits):
        self._semantic_hits = semantic_hits
        self._text_hits = text_hits
        self.semantic_calls = []
        self.text_calls = []

    def search_semantic(self, query: str, top_k: int = 5, source_filter=None, **kwargs):
        self.semantic_calls.append((query, top_k, source_filter))
        return list(self._semantic_hits[:top_k])

    def search(self, query: str, top_k: int = 5, source_filter=None, **kwargs):
        self.text_calls.append((query, top_k, source_filter))
        return list(self._text_hits[:top_k])


@pytest.mark.unit
def test_rrf_fuse_ranked_lists_preserves_distinct_dict_hits():
    list_a = [_make_dict_hit(i, f"条文内容{i}", score=0.9 - i * 0.01) for i in range(10)]
    list_b = [
        _make_dict_hit(9, "条文内容9", score=0.95),
        _make_dict_hit(0, "条文内容0", score=0.90),
    ]

    fused = rrf_fuse_ranked_lists([list_a, list_b], k=60, limit=10)
    assert len(fused) == 10
    assert fused[0]["metadata"]["chunk_id"] == "法律/测试法.pdf_c0"
    assert fused[1]["metadata"]["chunk_id"] == "法律/测试法.pdf_c9"
    assert fused[0]["metadata"]["rrf_score"] > fused[1]["metadata"]["rrf_score"]


@pytest.mark.unit
def test_dict_compatibility_across_bm25_dedup_rerank_and_render():
    d1 = _make_dict_hit(1, "关于试用期期限及工资标准的规定", score=0.7)
    d2 = _make_dict_hit(2, "编码 YB0102001 限门诊使用", score=0.5)
    d2_dup = _make_dict_hit(2, "编码 YB0102001 限门诊使用", score=0.95)

    deduped = deduplicate_and_rank_hits([d1, d2, d2_dup], limit=5)
    assert len(deduped) == 2
    assert deduped[0]["score"] == 0.95

    ranked = bm25_rank_hits("YB0102001 门诊", deduped)
    assert ranked[0]["metadata"]["chunk_id"].endswith("_c2")

    corpus_hits = bm25_search_corpus("YB0102001", deduped, limit=2)
    assert len(corpus_hits) == 1
    assert corpus_hits[0]["score"] > 0

    reranked = _apply_rerank_results(
        {"results": [{"index": 1, "relevance_score": 0.99}, {"index": 0, "relevance_score": 0.11}]},
        deduped,
        limit=2,
    )
    assert reranked[0]["metadata"]["rerank_score"] == 0.99

    report = render_rag_report(reranked, expansion_count=2)
    assert "第2页" in report or "第3页" in report
    assert "[CITE:" in report


@pytest.mark.unit
def test_rag_pdf_hit_to_memory_item_maps_nested_and_top_level_fields():
    nested_hit = _make_dict_hit(0, "民间借贷利率上限为LPR四倍", score=0.88)
    item = rag_pdf_hit_to_memory_item(nested_hit)
    assert isinstance(item, MemoryItem)
    assert item.content == "民间借贷利率上限为LPR四倍"
    assert item.score == 0.88
    assert item.metadata["chunk_id"] == "法律/测试法.pdf_c0"
    assert item.metadata["heading_path"] == "测试法 > 第一章 > 第1条"
    assert item.metadata["page_num"] == 1
    assert item.metadata["source_type"] == "rag_pdf"

    flat_hit = {"text": "平铺字段文本", "score": 0.66, "source": "行政法规/a.pdf", "page_num": 3}
    flat_item = rag_pdf_hit_to_memory_item(flat_hit)
    assert flat_item.content == "平铺字段文本"
    assert flat_item.metadata["source"] == "行政法规/a.pdf"
    assert flat_item.metadata["heading_path"] == "行政法规/a.pdf"
    assert flat_item.metadata["page_num"] == 3


@pytest.mark.unit
@pytest.mark.asyncio
async def test_rag_pdf_adapter_and_rag_tool_end_to_end(monkeypatch, tmp_path):
    monkeypatch.delenv("RERANK_API_URL", raising=False)

    sem_hits = [
        _make_dict_hit(0, "普通合同条款说明", score=0.91),
        _make_dict_hit(1, "试用期最长不得超过六个月", score=0.75, source="法律/劳动合同法.pdf"),
    ]
    txt_hits = [
        _make_dict_hit(1, "试用期最长不得超过六个月", score=0.89, source="法律/劳动合同法.pdf"),
        _make_dict_hit(2, "商业秘密侵权损害赔偿", score=0.55, source="法律/反不正当竞争法.pdf"),
    ]
    fake_ret = _FakeRetriever(sem_hits, txt_hits)
    adapter = RagPdfIndexAdapter(retriever=fake_ret)

    recalled = await adapter.recall("试用期", limit=2)
    assert len(recalled) == 2
    assert all(isinstance(x, MemoryItem) for x in recalled)

    bm25_res = await adapter.search_bm25("试用期", limit=2)
    assert len(bm25_res) == 2

    fused = await adapter.search_hybrid_expanded(
        "试用期最长几个月",
        limit=2,
        enable_bm25=True,
        enable_mqe=True,
        enable_hyde=True,
        mqe_queries=["劳动合同试用期上限"],
        hyde_doc="劳动合同期限三年以上固定期限的，试用期不得超过六个月。",
        use_rerank_api=False,
    )
    assert len(fused) == 2
    assert fused[0].metadata["source"] == "法律/劳动合同法.pdf"
    assert "rrf_score" in fused[0].metadata

    tool = RAGTool(knowledge_base_path=str(tmp_path / "kb"))
    report = await tool.search_knowledge_expanded(
        "试用期",
        limit=2,
        enable_mqe=False,
        enable_hyde=False,
        semantic_backend=adapter,
    )
    assert "劳动合同法.pdf" in report
    assert "[CITE:" in report


@pytest.mark.unit
@pytest.mark.asyncio
async def test_rag_pdf_adapter_legal_guard_filters_abolished_and_cross_branch(monkeypatch, tmp_path):
    monkeypatch.delenv("RERANK_API_URL", raising=False)

    sem_hits = [
        {
            "text": "合同法旧条文",
            "score": 0.99,
            "metadata": {
                "chunk_id": "c_old_contract",
                "source": "中华人民共和国合同法_19990315_aaa111",
                "category": "法律",
                "page_num": 1,
            },
        },
        {
            "text": "行政诉讼执行解释",
            "score": 0.95,
            "metadata": {
                "chunk_id": "c_admin_exec",
                "source": "最高人民法院关于适用《中华人民共和国行政诉讼法》的解释_20180206_bbb222",
                "category": "司法解释",
                "page_num": 10,
            },
        },
        {
            "text": "申请执行的期间为二年。",
            "score": 0.72,
            "metadata": {
                "chunk_id": "c_civil_exec",
                "source": "中华人民共和国民事诉讼法_20230901_ccc333",
                "category": "法律",
                "page_num": 20,
            },
        },
    ]
    fake_ret = _FakeRetriever(sem_hits, sem_hits)
    fake_ret.chunks = sem_hits
    adapter = RagPdfIndexAdapter(index_dir=tmp_path, output_dir=tmp_path, retriever=fake_ret)

    results = await adapter.search_hybrid_expanded(
        "法院判完了对方还是不还钱，申请强制执行的期限是多久？",
        limit=2,
        enable_bm25=True,
        enable_mqe=False,
        enable_hyde=False,
        use_rerank_api=False,
        enable_legal_guard=True,
    )
    sources = [r.metadata["source"] for r in results]
    assert "中华人民共和国合同法_19990315_aaa111" not in sources
    assert sources[0] == "中华人民共和国民事诉讼法_20230901_ccc333"


@pytest.mark.unit
def test_should_skip_remote_rerank_on_exact_citation_or_unanimous_rrf():
    from app.core.rag.tool import _should_skip_remote_rerank

    # 1. 精确法名+条号已在 Top-1 命中 -> 跳过远程精排
    exact_cand = [
        MemoryItem(
            content="第五百七十七条 当事人一方不履行合同义务……",
            memory_type="semantic",
            score=0.8,
            metadata={"source": "中华人民共和国民法典_20200528_111", "rrf_score": 0.02},
        ),
        MemoryItem(
            content="其他条文",
            memory_type="semantic",
            score=0.7,
            metadata={"source": "其他法规", "rrf_score": 0.015},
        ),
    ]
    assert _should_skip_remote_rerank("《中华人民共和国民法典》第五百七十七条规定是什么？", exact_cand) is True

    # 2. 口语化法律咨询（即使双路 RRF 较高）仍走精排保精度
    unanimous = [
        MemoryItem(content="内容A", memory_type="semantic", score=0.9, metadata={"source": "A", "rrf_score": 0.0328}),
        MemoryItem(content="内容B", memory_type="semantic", score=0.8, metadata={"source": "B", "rrf_score": 0.0260}),
    ]
    assert _should_skip_remote_rerank("普通口语化法律咨询问题", unanimous) is False
