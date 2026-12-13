"""验证统一 Embedding 引擎的配置驱动行为（零真实模型下载与外网请求）。"""

from unittest.mock import MagicMock
import numpy as np

from app.core.memory.embedding import (
    BGE_QUERY_INSTRUCTION,
    DEFAULT_EMBED_MODEL,
    LocalEmbeddingEngine,
    embedding_engine,
)


def _reset_engine_state():
    embedding_engine.model = None
    embedding_engine._loaded_model_name = None
    embedding_engine._load_attempted_for = None
    embedding_engine._explicit_model_name = None


def test_default_model_and_offline_dim(monkeypatch):
    _reset_engine_state()
    monkeypatch.delenv("RAG_EMBED_MODEL", raising=False)
    monkeypatch.delenv("RAG_EMBED_BASE_URL", raising=False)
    monkeypatch.delenv("RAG_EMBED_DIM", raising=False)
    monkeypatch.setenv("DISABLE_LOCAL_EMBEDDING", "1")

    assert embedding_engine.model_name == DEFAULT_EMBED_MODEL
    vec = embedding_engine.embed_query("医保目录查询")
    assert len(vec) == 384
    assert all(v == 0.0 for v in vec)


def test_bge_model_env_override_and_query_instruction(monkeypatch):
    _reset_engine_state()
    monkeypatch.setenv("RAG_EMBED_MODEL", "BAAI/bge-small-zh-v1.5")
    monkeypatch.delenv("RAG_EMBED_BASE_URL", raising=False)
    monkeypatch.delenv("RAG_EMBED_DIM", raising=False)
    monkeypatch.setenv("DISABLE_LOCAL_EMBEDDING", "1")

    assert embedding_engine.model_name == "BAAI/bge-small-zh-v1.5"
    assert len(embedding_engine.embed_query("超适应症用药")) == 512

    # 模拟真实 SentenceTransformer，验证 BGE 查询侧自动拼接指令前缀且传 normalize_embeddings=True
    fake_model = MagicMock()
    fake_model.encode.return_value = np.array([[0.25] * 512], dtype=np.float32)
    embedding_engine.model = fake_model
    embedding_engine._loaded_model_name = "BAAI/bge-small-zh-v1.5"
    embedding_engine._load_attempted_for = "BAAI/bge-small-zh-v1.5"

    out = embedding_engine.embed_query("血液透析")
    assert len(out) == 512
    fake_model.encode.assert_called_once_with(
        [BGE_QUERY_INSTRUCTION + "血液透析"], normalize_embeddings=True
    )


def test_remote_api_mode_and_fallback(monkeypatch):
    _reset_engine_state()
    monkeypatch.setenv("RAG_EMBED_BASE_URL", "https://api.example.com/v1")
    monkeypatch.setenv("RAG_EMBED_API_KEY", "test-key")
    monkeypatch.setenv("RAG_EMBED_MODEL", "BAAI/bge-m3")
    monkeypatch.setenv("RAG_EMBED_DIM", "1024")

    captured = {}

    class _Resp:
        def raise_for_status(self):
            return None

        def json(self):
            return {
                "data": [
                    {"index": 1, "embedding": [0.2] * 1024},
                    {"index": 0, "embedding": [0.1] * 1024},
                ]
            }

    class _Client:
        def __init__(self, timeout=60.0):
            captured["timeout"] = timeout

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def post(self, url, json=None, headers=None):
            captured["url"] = url
            captured["json"] = json
            captured["headers"] = headers
            return _Resp()

    import httpx

    monkeypatch.setattr(httpx, "Client", _Client)

    docs = embedding_engine.embed_documents(["文本A", "文本B"])
    assert captured["url"] == "https://api.example.com/v1/embeddings"
    assert captured["json"] == {"input": ["文本A", "文本B"], "model": "BAAI/bge-m3"}
    assert captured["headers"]["Authorization"] == "Bearer test-key"
    assert docs == [[0.1] * 1024, [0.2] * 1024]

    # 模拟远端请求失败时平滑降级到 RAG_EMBED_DIM 零向量
    class _FailingClient(_Client):
        def post(self, url, json=None, headers=None):
            raise RuntimeError("network timeout")

    monkeypatch.setattr(httpx, "Client", _FailingClient)
    fallback_q = embedding_engine.embed_query("降级测试")
    assert len(fallback_q) == 1024
    assert all(v == 0.0 for v in fallback_q)
    _reset_engine_state()


def test_semantic_memory_and_model_manager_reuse_singleton():
    from app.core.memory.semantic_memory import CognitiveMemoryManager
    from app.infra.model_manager import model_manager

    mgr = CognitiveMemoryManager()
    mgr._init_components()
    assert mgr._local_engine is embedding_engine
    assert model_manager.local_embedder is embedding_engine
    assert isinstance(embedding_engine, LocalEmbeddingEngine)
