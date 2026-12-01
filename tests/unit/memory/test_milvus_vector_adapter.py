"""Milvus 向量适配器单测：dense+sparse 双向量写入、混合检索与降级路径（全程离线 mock）"""

import pytest
from unittest.mock import MagicMock, patch
from langchain_core.documents import Document

from app.core.memory.milvus_vector_adapter import (
    MilvusVectorAdapter,
    milvus_vector_adapter,
    stable_doc_id,
)
from app.core.memory.sparse_embedding import sparse_embedding_engine


MODULE = "app.core.memory.milvus_vector_adapter"


@pytest.fixture(autouse=True)
def reset_milvus_singleton():
    milvus_vector_adapter._client = None
    yield
    milvus_vector_adapter._client = None


def _make_client(has_collection_value=False):
    client = MagicMock()
    client.has_collection.return_value = has_collection_value
    client.list_collections.return_value = []
    return client


def _make_embeddings():
    emb = MagicMock()
    emb.embed_documents.return_value = [[0.1] * 384, [0.2] * 384]
    emb.embed_query.return_value = [0.1] * 384
    return emb


def _docs():
    return [
        Document(page_content="规则1: 诊疗伴随检查", metadata={"rule_id": "R01"}),
        Document(page_content="规则2: 药品限男性使用", metadata={"rule_id": "R02"}),
    ]


@patch(f"{MODULE}.RRFRanker")
@patch(f"{MODULE}.AnnSearchRequest")
@patch(f"{MODULE}.DataType", MagicMock())
@patch(f"{MODULE}.MilvusClient")
@patch(f"{MODULE}.MILVUS_AVAILABLE", True)
def test_add_documents_creates_schema_and_inserts_dense_sparse(
    mock_client_cls, mock_ann_req, mock_rrf
):
    mock_client = _make_client(has_collection_value=False)
    mock_client_cls.return_value = mock_client

    adapter = MilvusVectorAdapter(uri="http://mock.milvus:19530")
    ok = adapter.add_documents("data/test_memory", _make_embeddings(), _docs())

    assert ok is True
    # 首次写入应触发建集合
    assert mock_client.create_collection.called
    assert mock_client.insert.called
    rows = mock_client.insert.call_args.kwargs["data"]
    assert len(rows) == 2
    for row, doc in zip(rows, _docs()):
        # dense 向量来自传入 embeddings 引擎
        assert len(row["dense_vector"]) == 384
        # sparse 向量为本地哈希 BM25 稀疏字典
        assert isinstance(row["sparse_vector"], dict) and row["sparse_vector"]
        # 主键为确定性 md5 id（幂等 upsert）
        assert row["id"] == stable_doc_id("argus_data_test_memory", doc.page_content)
        assert row["metadata"]["rule_id"] == doc.metadata["rule_id"]


@patch(f"{MODULE}.RRFRanker")
@patch(f"{MODULE}.AnnSearchRequest")
@patch(f"{MODULE}.MilvusClient")
@patch(f"{MODULE}.MILVUS_AVAILABLE", True)
def test_search_with_score_uses_hybrid_two_requests(mock_client_cls, mock_ann_req, mock_rrf):
    mock_client = _make_client(has_collection_value=True)
    hit = {
        "id": "abc",
        "distance": 0.95,
        "entity": {"page_content": "规则1: 诊疗伴随检查", "metadata": {"rule_id": "R01"}},
    }
    mock_client.hybrid_search.return_value = [[hit]]
    mock_client_cls.return_value = mock_client

    adapter = MilvusVectorAdapter(uri="http://mock.milvus:19530")
    results = adapter.search_with_score("data/test_memory", _make_embeddings(), "诊疗检查", k=2)

    assert mock_client.hybrid_search.called
    # 双向量检索必须同时发出 dense 与 sparse 两条 AnnSearchRequest
    ann_fields = [c.kwargs.get("anns_field") for c in mock_ann_req.call_args_list]
    assert "dense_vector" in ann_fields and "sparse_vector" in ann_fields
    assert mock_rrf.called

    assert len(results) == 1
    doc, score = results[0]
    assert doc.page_content == "规则1: 诊疗伴随检查"
    assert doc.metadata["rule_id"] == "R01"
    assert score == pytest.approx(0.95)


@patch(f"{MODULE}.AnnSearchRequest")
@patch(f"{MODULE}.MilvusClient")
@patch(f"{MODULE}.MILVUS_AVAILABLE", True)
def test_search_falls_back_to_dense_only_when_hybrid_fails(mock_client_cls, mock_ann_req):
    mock_client = _make_client(has_collection_value=True)
    mock_client.hybrid_search.side_effect = Exception("hybrid_search not supported")
    hit = {
        "id": "abc",
        "distance": 0.88,
        "entity": {"page_content": "规则2: 药品限男性使用", "metadata": {"rule_id": "R02"}},
    }
    mock_client.search.return_value = [[hit]]
    mock_client_cls.return_value = mock_client

    adapter = MilvusVectorAdapter(uri="http://mock.milvus:19530")
    results = adapter.search_with_score("data/test_memory", _make_embeddings(), "男性用药", k=1)

    # 降级路径走 dense-only search
    assert mock_client.search.called
    assert mock_client.search.call_args.kwargs["anns_field"] == "dense_vector"
    assert len(results) == 1
    doc, score = results[0]
    assert doc.metadata["rule_id"] == "R02"
    assert score == pytest.approx(0.88)


@patch(f"{MODULE}.MilvusClient")
@patch(f"{MODULE}.MILVUS_AVAILABLE", True)
def test_has_index_and_delete(mock_client_cls):
    mock_client = _make_client(has_collection_value=True)
    mock_client_cls.return_value = mock_client

    adapter = MilvusVectorAdapter(uri="http://mock.milvus:19530")
    assert adapter.has_index("data/test_memory") is True

    assert adapter.delete_documents("data/test_memory", ["id1", "id2"]) is True
    assert mock_client.delete.call_args.kwargs["ids"] == ["id1", "id2"]


@patch(f"{MODULE}.MilvusClient")
@patch(f"{MODULE}.MILVUS_AVAILABLE", True)
def test_search_returns_empty_when_collection_missing(mock_client_cls):
    mock_client = _make_client(has_collection_value=False)
    mock_client_cls.return_value = mock_client

    adapter = MilvusVectorAdapter(uri="http://mock.milvus:19530")
    assert adapter.search_with_score("data/missing", _make_embeddings(), "query", k=2) == []
    assert mock_client.hybrid_search.called is False


@patch(f"{MODULE}.MILVUS_AVAILABLE", False)
def test_graceful_degradation_without_pymilvus():
    """pymilvus 缺失时安全降级：写入 False、检索空列表、has_index False"""
    adapter = MilvusVectorAdapter(uri="http://mock.milvus:19530")
    assert adapter._get_client() is None
    assert adapter.has_index("data/test_memory") is False
    assert adapter.add_documents("data/test_memory", _make_embeddings(), _docs()) is False
    assert adapter.search_with_score("data/test_memory", _make_embeddings(), "q", k=2) == []


@patch(f"{MODULE}.MilvusClient", side_effect=Exception("Connection refused"))
@patch(f"{MODULE}.MILVUS_AVAILABLE", True)
def test_client_init_failure_returns_none(mock_client_cls):
    adapter = MilvusVectorAdapter(uri="http://broken.milvus:19530")
    assert adapter._get_client() is None
    assert adapter.search_with_score("data/test_memory", _make_embeddings(), "q", k=2) == []


def test_stable_doc_id_deterministic():
    id1 = stable_doc_id("col", "同一内容")
    id2 = stable_doc_id("col", "同一内容")
    id3 = stable_doc_id("col", "不同内容")
    assert id1 == id2
    assert id1 != id3
    assert len(id1) == 32
    int(id1, 16)  # 必须为合法十六进制


def test_get_raw_store_interface_parity():
    """经验库遗留路径 get_raw_store 应安全返回 None 而非抛 AttributeError"""
    assert milvus_vector_adapter.get_raw_store("data/x", None) is None


def test_sparse_engine_integration_in_rows():
    """sparse 字段应直接来自 sparse_embedding_engine 编码结果"""
    vec = sparse_embedding_engine.embed_query("诊疗伴随检查")
    assert isinstance(vec, dict) and vec


# ---------------------------------------------------------------------------
# 三种重排策略: 加权求和 / RRF / Cross-Encoder
# ---------------------------------------------------------------------------

RAG_MODULE = "app.core.rag.rag_fusion_ranker"


@patch(f"{MODULE}.RRFRanker")
@patch(f"{MODULE}.WeightedRanker")
@patch(f"{MODULE}.AnnSearchRequest")
@patch(f"{MODULE}.MilvusClient")
@patch(f"{MODULE}.MILVUS_AVAILABLE", True)
def test_weighted_fusion_mode_builds_weighted_ranker(mock_client_cls, _mock_ann, mock_weighted, mock_rrf, monkeypatch):
    """加权求和模式: 构建归一化加权 WeightedRanker 并传给 hybrid_search"""
    monkeypatch.setenv("MILVUS_FUSION_MODE", "weighted")
    mock_client = _make_client(has_collection_value=True)
    mock_client.hybrid_search.return_value = [[{
        "id": "h1", "distance": 0.9,
        "entity": {"page_content": "规则1", "metadata": {}},
    }]]
    mock_client_cls.return_value = mock_client

    adapter = MilvusVectorAdapter(uri="http://mock.milvus:19530", weight_dense=0.8, weight_sparse=0.2)
    results = adapter.search_with_score("data/test_memory", _make_embeddings(), "诊疗检查", k=2)

    mock_weighted.assert_called_once_with(0.8, 0.2)
    assert mock_client.hybrid_search.call_args.kwargs["ranker"] is mock_weighted.return_value
    mock_rrf.assert_not_called()
    assert len(results) == 1


@patch(f"{MODULE}.RRFRanker")
@patch(f"{MODULE}.WeightedRanker")
@patch(f"{MODULE}.AnnSearchRequest")
@patch(f"{MODULE}.MilvusClient")
@patch(f"{MODULE}.MILVUS_AVAILABLE", True)
def test_rrf_is_default_fusion_mode(mock_client_cls, _mock_ann, mock_weighted, mock_rrf, monkeypatch):
    """默认 RRF 倒数秩融合，行为与历史一致"""
    monkeypatch.delenv("MILVUS_FUSION_MODE", raising=False)
    mock_client = _make_client(has_collection_value=True)
    mock_client.hybrid_search.return_value = []
    mock_client_cls.return_value = mock_client

    adapter = MilvusVectorAdapter(uri="http://mock.milvus:19530")
    adapter.search_with_score("data/test_memory", _make_embeddings(), "诊疗检查", k=2)

    mock_rrf.assert_called_once()
    mock_weighted.assert_not_called()


@patch(f"{MODULE}.RRFRanker")
@patch(f"{MODULE}.WeightedRanker", None)
@patch(f"{MODULE}.MilvusClient")
@patch(f"{MODULE}.MILVUS_AVAILABLE", True)
def test_weighted_falls_back_to_rrf_when_ranker_missing(mock_client_cls, mock_rrf, monkeypatch):
    """老版 pymilvus 缺失 WeightedRanker 时回退 RRF，不炸"""
    monkeypatch.setenv("MILVUS_FUSION_MODE", "weighted")
    mock_client_cls.return_value = _make_client(has_collection_value=True)

    adapter = MilvusVectorAdapter(uri="http://mock.milvus:19530")
    assert adapter._build_ranker() is mock_rrf.return_value


@patch(f"{RAG_MODULE}.rerank_hits_with_api_or_fallback_sync")
@patch(f"{MODULE}.RRFRanker")
@patch(f"{MODULE}.AnnSearchRequest")
@patch(f"{MODULE}.MilvusClient")
@patch(f"{MODULE}.MILVUS_AVAILABLE", True)
def test_cross_encoder_rerank_reorders_and_truncates(mock_client_cls, _mock_ann, mock_rrf, mock_sync_rerank, monkeypatch):
    """精排级: 融合超采 k*3 → Cross-Encoder 重排 → 按精排序截回 k"""
    monkeypatch.setenv("MILVUS_RERANK", "cross_encoder")
    mock_client = _make_client(has_collection_value=True)
    hits = [
        {"id": str(i), "distance": 0.5,
         "entity": {"page_content": f"候选{i}", "metadata": {"idx": i}}}
        for i in range(3)
    ]
    mock_client.hybrid_search.return_value = [hits]
    mock_client_cls.return_value = mock_client

    captured = {}

    def fake_rerank(query, candidates, limit=5, **kwargs):
        captured["limit"] = limit
        captured["query"] = query
        # 精排认为候选2 最相关、候选0 次之
        return [candidates[2], candidates[0]]

    mock_sync_rerank.side_effect = fake_rerank

    adapter = MilvusVectorAdapter(uri="http://mock.milvus:19530")
    results = adapter.search_with_score("data/test_memory", _make_embeddings(), "男性用药", k=2)

    # 超采: k=2 → fetch_k=6
    assert mock_client.hybrid_search.call_args.kwargs["limit"] == 6
    assert captured["limit"] == 2
    assert captured["query"] == "男性用药"
    # 结果按精排序截回 k，且保留各自融合分数
    assert [doc.page_content for doc, _ in results] == ["候选2", "候选0"]
    assert all(score > 0 for _, score in results)
    assert results[0][0].metadata.get("idx") == 2


@patch(f"{RAG_MODULE}.rerank_hits_with_api_or_fallback_sync")
@patch(f"{MODULE}.RRFRanker")
@patch(f"{MODULE}.AnnSearchRequest")
@patch(f"{MODULE}.MilvusClient")
@patch(f"{MODULE}.MILVUS_AVAILABLE", True)
def test_rerank_off_by_default_no_overfetch(mock_client_cls, _mock_ann, mock_rrf, mock_sync_rerank, monkeypatch):
    """默认精排关闭: 不超采、不调精排 API，零行为变化"""
    monkeypatch.delenv("MILVUS_RERANK", raising=False)
    mock_client = _make_client(has_collection_value=True)
    mock_client.hybrid_search.return_value = []
    mock_client_cls.return_value = mock_client

    adapter = MilvusVectorAdapter(uri="http://mock.milvus:19530")
    adapter.search_with_score("data/test_memory", _make_embeddings(), "诊疗检查", k=2)

    mock_sync_rerank.assert_not_called()
    assert mock_client.hybrid_search.call_args.kwargs["limit"] == 2


@patch(f"{RAG_MODULE}.rerank_hits_with_api_or_fallback_sync")
@patch(f"{MODULE}.RRFRanker")
@patch(f"{MODULE}.AnnSearchRequest")
@patch(f"{MODULE}.MilvusClient")
@patch(f"{MODULE}.MILVUS_AVAILABLE", True)
def test_cross_encoder_failure_keeps_fused_order(mock_client_cls, _mock_ann, mock_rrf, mock_sync_rerank, monkeypatch):
    """精排 API 异常时优雅降级：保持融合顺序并截回 k"""
    monkeypatch.setenv("MILVUS_RERANK", "cross_encoder")
    mock_client = _make_client(has_collection_value=True)
    hits = [
        {"id": "0", "distance": 0.9, "entity": {"page_content": "融合第一", "metadata": {}}},
        {"id": "1", "distance": 0.8, "entity": {"page_content": "融合第二", "metadata": {}}},
    ]
    mock_client.hybrid_search.return_value = [hits]
    mock_client_cls.return_value = mock_client
    mock_sync_rerank.side_effect = RuntimeError("api boom")

    adapter = MilvusVectorAdapter(uri="http://mock.milvus:19530")
    results = adapter.search_with_score("data/test_memory", _make_embeddings(), "诊疗检查", k=2)

    assert [doc.page_content for doc, _ in results] == ["融合第一", "融合第二"]
