import pytest

from app.core.rag.law_metadata_guard import apply_legal_branch_rerank_adjustment


def _make_hit(source: str, score: float, legal_branch: str = "civil"):
    return {
        "content": f"{source} 条文正文",
        "score": score,
        "metadata": {
            "source": source,
            "rerank_score": score,
            "legal_branch": legal_branch,
        },
    }


@pytest.mark.unit
def test_procedural_renumbering_decision_demoted_below_substantive_law():
    hits = [
        _make_hit("最高人民法院关于调整司法解释等文件中引用《中华人民共和国民事诉讼法》条文序号的决定_20081216", 0.92, "civil_procedure"),
        _make_hit("最高人民法院关于审理民间借贷案件适用法律若干问题的规定_20200819", 0.85, "civil"),
    ]
    registry = {
        h["metadata"]["source"]: {"legal_branch": h["metadata"]["legal_branch"], "is_active": True}
        for h in hits
    }
    adjusted = apply_legal_branch_rerank_adjustment(
        hits,
        "朋友借钱逾期不还，约定利息最高能受到法律保护到多少？",
        registry,
    )
    assert "民间借贷" in adjusted[0]["metadata"]["source"]


@pytest.mark.unit
def test_civil_procedure_beats_conflicting_admin_laws():
    hits = [
        _make_hit("中华人民共和国行政诉讼法_20170627", 0.91, "admin_procedure"),
        _make_hit("中华人民共和国民事诉讼法_20230901", 0.78, "civil_procedure"),
    ]
    registry = {
        h["metadata"]["source"]: {"legal_branch": h["metadata"]["legal_branch"], "is_active": True}
        for h in hits
    }
    adjusted = apply_legal_branch_rerank_adjustment(
        hits,
        "对一审民事判决不服，要在收到判决书多久内提起上诉？",
        registry,
    )
    assert "民事诉讼法" in adjusted[0]["metadata"]["source"]


@pytest.mark.unit
async def test_rerank_candidate_pool_capped_at_10_for_limit_5(monkeypatch):
    from app.core.rag import rag_fusion_ranker, tool

    class _Backend:
        async def recall(self, query, limit=10, source_filter=None):
            return [
                _make_hit(f"law_{i}", 1.0 - i * 0.01)
                for i in range(25)
            ]

    captured = {}

    async def _fake_rerank(*, query, candidates, limit=5, **kwargs):
        captured["candidate_count"] = len(candidates)
        return candidates[:limit]

    monkeypatch.setattr(rag_fusion_ranker, "rerank_hits_with_api_or_fallback", _fake_rerank)

    await tool.retrieve_hybrid_expanded_hits(
        "测试问题",
        backend=_Backend(),
        limit=5,
        enable_bm25=False,
        enable_mqe=False,
        enable_hyde=False,
        use_rerank_api=True,
    )
    assert captured["candidate_count"] == 10


@pytest.mark.unit
def test_adapter_reuses_calibrated_retriever_registry(tmp_path):
    from app.core.rag.rag_pdf_adapter import RagPdfIndexAdapter

    class _FakeRetriever:
        _law_registry = {"cpl_2012": {"is_active": True, "canonical_name": "刑事诉讼法"}}
        chunks = []

    raw_path = tmp_path / "law_registry_meta.json"
    raw_path.write_text('{"cpl_2012": {"is_active": false, "superseded_by": "cpl_2018_corrupt"}}', encoding="utf-8")

    adapter = RagPdfIndexAdapter(index_dir=tmp_path, retriever=_FakeRetriever())
    meta = adapter._ensure_registry_meta()
    assert meta["cpl_2012"]["is_active"] is True


@pytest.mark.unit
async def test_fast_path_skips_slow_fallback_when_top1_rerank_confident(monkeypatch):
    from app.core.memory import rag_utils
    from app.core.rag import rag_fusion_ranker, tool

    class _Backend:
        async def recall(self, query, limit=10, source_filter=None):
            return [_make_hit("civil_code", 0.9)]

    async def _fake_rerank(*, query, candidates, limit=5, **kwargs):
        candidates[0]["metadata"]["rerank_score"] = 0.45
        return candidates[:limit]

    called = {"n": 0}

    async def _fake_intents(query, **kwargs):
        called["n"] += 1
        return ["民间借贷 举证责任"]

    monkeypatch.setattr(rag_fusion_ranker, "rerank_hits_with_api_or_fallback", _fake_rerank)
    monkeypatch.setattr(rag_utils, "extract_legal_search_intents", _fake_intents, raising=False)

    hits, _ = await tool.retrieve_hybrid_expanded_hits(
        "测试问题",
        backend=_Backend(),
        limit=5,
        enable_bm25=False,
        enable_mqe=False,
        enable_hyde=False,
        use_rerank_api=True,
        auto_slow_fallback=True,
    )
    assert called["n"] == 0
    assert hits[0]["metadata"]["source"] == "civil_code"


@pytest.mark.unit
async def test_low_rerank_score_triggers_single_shot_legal_intent_rescue(monkeypatch):
    from app.core.memory import rag_utils
    from app.core.rag import rag_fusion_ranker, tool

    class _Backend:
        async def recall(self, query, limit=10, source_filter=None):
            if "民间借贷" in query:
                return [_make_hit("private_lending_2020", 0.95)]
            # 候选只有 1 条时会跳过远程精排（无得分可判断），所以快轨返回 2 条弱相关候选
            return [_make_hit("partnership_law", 0.5), _make_hit("company_law", 0.4)]

    async def _fake_rerank(*, query, candidates, limit=5, **kwargs):
        for c in candidates:
            src = c["metadata"]["source"]
            c["metadata"]["rerank_score"] = 0.88 if src == "private_lending_2020" else 0.028
        return sorted(candidates, key=lambda x: x["metadata"]["rerank_score"], reverse=True)[:limit]

    called = {"n": 0}

    async def _fake_intents(query, **kwargs):
        called["n"] += 1
        return ["民间借贷 仅凭转账凭证 举证责任"]

    monkeypatch.setattr(rag_fusion_ranker, "rerank_hits_with_api_or_fallback", _fake_rerank)
    monkeypatch.setattr(rag_utils, "extract_legal_search_intents", _fake_intents, raising=False)

    hits, _ = await tool.retrieve_hybrid_expanded_hits(
        "我只凭银行转账记录告对方还钱，但他说那是合伙做生意的出资款",
        backend=_Backend(),
        limit=5,
        enable_bm25=False,
        enable_mqe=False,
        enable_hyde=False,
        use_rerank_api=True,
        auto_slow_fallback=True,
    )
    assert called["n"] == 1
    assert hits[0]["metadata"]["source"] == "private_lending_2020"
    assert hits[0]["metadata"]["rerank_score"] == 0.88


@pytest.mark.unit
async def test_slow_fallback_error_gracefully_returns_fast_hits(monkeypatch):
    from app.core.memory import rag_utils
    from app.core.rag import rag_fusion_ranker, tool

    class _Backend:
        async def recall(self, query, limit=10, source_filter=None):
            return [_make_hit("partnership_law", 0.5)]

    async def _fake_rerank(*, query, candidates, limit=5, **kwargs):
        candidates[0]["metadata"]["rerank_score"] = 0.028
        return candidates[:limit]

    async def _boom(query, **kwargs):
        raise RuntimeError("llm unavailable")

    monkeypatch.setattr(rag_fusion_ranker, "rerank_hits_with_api_or_fallback", _fake_rerank)
    monkeypatch.setattr(rag_utils, "extract_legal_search_intents", _boom, raising=False)

    hits, _ = await tool.retrieve_hybrid_expanded_hits(
        "测试低分兜底容错",
        backend=_Backend(),
        limit=5,
        enable_bm25=False,
        enable_mqe=False,
        enable_hyde=False,
        use_rerank_api=True,
        auto_slow_fallback=True,
    )
    assert len(hits) == 1
    assert hits[0]["metadata"]["source"] == "partnership_law"
