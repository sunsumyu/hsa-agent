"""本地哈希 BM25 稀疏编码器单测：确定性、分词策略与归一化"""

import math

import pytest

from app.core.memory.sparse_embedding import (
    HashedBM25SparseEmbedding,
    tokenize,
)


@pytest.fixture(scope="module")
def engine():
    return HashedBM25SparseEmbedding(dim=1 << 14)


def test_tokenize_cjk_unigram_and_bigram():
    tokens = tokenize("药品限男性使用")
    # 单字覆盖
    assert "药" in tokens and "男" in tokens
    # 二元组覆盖
    assert "药品" in tokens and "男性" in tokens


def test_tokenize_latin_lowercase_words():
    tokens = tokenize("SELECT Count FROM Yb_Fymx")
    assert "select" in tokens and "count" in tokens and "fymx" in tokens


def test_tokenize_empty_returns_empty():
    assert tokenize("") == []
    assert tokenize("   ") == []


def test_encode_empty_text_returns_empty_dict(engine):
    assert engine.embed_query("") == {}


def test_determinism_across_instances():
    """[红线] 稀疏向量必须跨实例/跨进程确定 (crc32 而非内建 hash)"""
    e1 = HashedBM25SparseEmbedding(dim=1 << 14)
    e2 = HashedBM25SparseEmbedding(dim=1 << 14)
    text = "药品限男性使用 SELECT count"
    assert e1.embed_query(text) == e2.embed_query(text)
    assert e1.embed_documents([text]) == e2.embed_documents([text])


def test_sublinear_tf_and_l2_normalization(engine):
    text = "规则 规则 规则"
    vec = engine.embed_query(text)
    assert vec
    norm = math.sqrt(sum(v * v for v in vec.values()))
    assert norm == pytest.approx(1.0, abs=1e-4)
    assert all(v > 0 for v in vec.values())


def test_distinct_tokens_map_to_distinct_dims(engine):
    """不同 token 应映射到不同维度（小哈希空间下允许极小概率碰撞，此处 token 数远小于维度）"""
    vec = engine.embed_query("药品 检查 男性 女性")
    assert len(vec) >= 4


def test_batch_encoding_shape(engine):
    texts = ["药品限男性", "", "SELECT * FROM t1"]
    results = engine.embed_documents(texts)
    assert len(results) == 3
    assert results[1] == {}
    assert all(isinstance(r, dict) for r in results)
