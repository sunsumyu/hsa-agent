"""
Red unit tests for rag_fusion_ranker deep module.
Tests:
- deduplicate_and_rank_hits (dedup by heading_path and prefix, pick highest score, top-k)
- render_rag_report (format results with source, path, content)
- extract_file_content (file reading fallback)
"""

import os
from types import SimpleNamespace
from unittest.mock import MagicMock
import pytest
from app.core.rag.rag_fusion_ranker import (
    deduplicate_and_rank_hits,
    bm25_rank_hits,
    rrf_fuse_ranked_lists,
    rerank_hits_with_api_or_fallback,
    rerank_hits_with_api_or_fallback_sync,
    render_rag_report,
    extract_file_content,
)


class TestRAGFusionRanker:
    def test_deduplicate_and_rank_hits(self):
        item1 = SimpleNamespace(
            content="这是一条审计规范文档内容",
            score=0.85,
            metadata={"source": "doc1.md", "heading_path": "H1/H2"}
        )
        item2 = SimpleNamespace(
            content="这是一条审计规范文档内容", # same prefix
            score=0.92,  # higher score
            metadata={"source": "doc1.md", "heading_path": "H1/H2"}
        )
        item3 = SimpleNamespace(
            content="另一条关于虚假住院的规则",
            score=0.70,
            metadata={"source": "doc2.md", "heading_path": "H1"}
        )

        ranked = deduplicate_and_rank_hits([item1, item2, item3], limit=2)
        assert len(ranked) == 2
        # item2 should win over item1 because of higher score
        assert ranked[0].score == 0.92
        assert ranked[1].score == 0.70

    def test_render_rag_report_empty(self):
        report = render_rag_report([], expansion_count=3)
        assert "未在知识库中找到相关合规性依据" in report

    def test_render_rag_report_formatted(self):
        item = SimpleNamespace(
            content="禁止对同一患者同日重复收取诊查费",
            score=0.95,
            metadata={"source": "国家医保飞检指引.pdf", "heading_path": "第三章/违规界定"}
        )
        report = render_rag_report([item], expansion_count=2)
        assert "基于 2 组查询扩展" in report
        assert "国家医保飞检指引.pdf" in report
        assert "第三章/违规界定" in report
        assert "禁止对同一患者同日重复收取诊查费" in report

    def test_extract_file_content_plain(self, tmp_path):
        test_file = tmp_path / "sample.txt"
        test_file.write_text("医保合规审计指引核心要点", encoding="utf-8")
        text = extract_file_content(str(test_file))
        assert "医保合规审计指引核心要点" in text

    def test_extract_file_content_nonexistent(self):
        assert extract_file_content("non_existent_file.xyz") == ""

    def test_bm25_rank_hits_exact_code_priority(self):
        generic = SimpleNamespace(
            content="关于医保药品超限使用的通用合规说明文档",
            score=0.95,
            metadata={"source": "a.md", "heading_path": "H1"}
        )
        exact = SimpleNamespace(
            content="编码 YB0102001 对应的药品仅限住院期间限工伤保险报销",
            score=0.60,
            metadata={"source": "b.md", "heading_path": "H2"}
        )
        ranked = bm25_rank_hits("YB0102001 报销限制", [generic, exact])
        assert ranked[0].metadata["heading_path"] == "H2"

    def test_rrf_fuse_ranked_lists_k60(self):
        doc_a = SimpleNamespace(content="条款A：重复收费", score=0.9, metadata={"heading_path": "A"})
        doc_b = SimpleNamespace(content="条款B：YB0102001 限门诊", score=0.7, metadata={"heading_path": "B"})
        doc_c = SimpleNamespace(content="条款C：分解住院", score=0.8, metadata={"heading_path": "C"})

        dense_list = [doc_a, doc_c, doc_b]  # doc_b 在 Dense 排第3
        bm25_list = [doc_b, doc_a]          # doc_b 在 BM25 排第1，doc_a 排第2

        # doc_a: 1/61 + 1/62; doc_b: 1/63 + 1/61; doc_c: 1/62
        fused = rrf_fuse_ranked_lists([dense_list, bm25_list], k=60, limit=2)
        assert len(fused) == 2
        assert fused[0].metadata["heading_path"] == "A"
        assert fused[1].metadata["heading_path"] == "B"
        assert fused[0].metadata["rrf_score"] > fused[1].metadata["rrf_score"]

    @pytest.mark.asyncio
    async def test_rerank_hits_fallback_when_no_api_url(self, monkeypatch):
        monkeypatch.delenv("RERANK_API_URL", raising=False)
        docs = [
            SimpleNamespace(content="d1", metadata={"heading_path": "1"}),
            SimpleNamespace(content="d2", metadata={"heading_path": "2"}),
            SimpleNamespace(content="d3", metadata={"heading_path": "3"}),
        ]
        res = await rerank_hits_with_api_or_fallback("query", docs, limit=2)
        assert [d.content for d in res] == ["d1", "d2"]

    @pytest.mark.asyncio
    async def test_rerank_hits_with_api_success_and_timeout_fallback(self, monkeypatch):
        from unittest.mock import AsyncMock, MagicMock

        docs = [
            SimpleNamespace(content="d1", metadata={"heading_path": "1"}),
            SimpleNamespace(content="d2", metadata={"heading_path": "2"}),
        ]

        mock_resp = MagicMock()
        mock_resp.raise_for_status.return_value = None
        mock_resp.json.return_value = {
            "results": [
                {"index": 1, "relevance_score": 0.98},
                {"index": 0, "relevance_score": 0.42},
            ]
        }
        mock_client = MagicMock()
        mock_client.__aenter__ = AsyncMock(return_value=mock_client)
        mock_client.__aexit__ = AsyncMock(return_value=None)
        mock_client.post = AsyncMock(return_value=mock_resp)

        monkeypatch.setattr("httpx.AsyncClient", lambda timeout=0.5: mock_client)
        res = await rerank_hits_with_api_or_fallback(
            "query", docs, limit=2, api_url="https://api.example.com/v1/rerank"
        )
        assert [d.content for d in res] == ["d2", "d1"]
        assert res[0].metadata["rerank_score"] == 0.98

        # Timeout / error fallback
        mock_client.post = AsyncMock(side_effect=TimeoutError("timeout"))
        fallback = await rerank_hits_with_api_or_fallback(
            "query", docs, limit=2, api_url="https://api.example.com/v1/rerank"
        )
        assert [d.content for d in fallback] == ["d1", "d2"]


class TestCrossEncoderSyncRerank:
    """同步精排助手 (供 Milvus 同步检索路径复用) 与字段泛化"""

    def test_item_text_supports_both_field_styles(self):
        from app.core.rag.rag_fusion_ranker import _item_text
        assert _item_text(SimpleNamespace(content="RAG")) == "RAG"
        assert _item_text(SimpleNamespace(page_content="Doc")) == "Doc"
        assert _item_text(SimpleNamespace(content="优先", page_content="兜底")) == "优先"
        assert _item_text(SimpleNamespace()) == ""

    def test_sync_rerank_success_reorders_page_content(self, monkeypatch):
        docs = [
            SimpleNamespace(page_content="d1", metadata={}),
            SimpleNamespace(page_content="d2", metadata={}),
            SimpleNamespace(page_content="d3", metadata={}),
        ]
        mock_resp = MagicMock()
        mock_resp.raise_for_status.return_value = None
        mock_resp.json.return_value = {
            "results": [
                {"index": 2, "relevance_score": 0.97},
                {"index": 0, "relevance_score": 0.42},
            ]
        }
        mock_client = MagicMock()
        mock_client.__enter__ = MagicMock(return_value=mock_client)
        mock_client.__exit__ = MagicMock(return_value=None)
        mock_client.post = MagicMock(return_value=mock_resp)
        monkeypatch.setattr("httpx.Client", lambda timeout=0.5: mock_client)

        res = rerank_hits_with_api_or_fallback_sync(
            "query", docs, limit=2, api_url="https://api.example.com/v1/rerank"
        )
        assert [d.page_content for d in res] == ["d3", "d1"]
        assert res[0].metadata["rerank_score"] == 0.97
        # page_content 字段泛化生效: 文档文本应取自 page_content 而非空串
        payload = mock_client.post.call_args.kwargs["json"]
        assert payload["documents"] == ["d1", "d2", "d3"]

    def test_sync_rerank_no_url_returns_original_order(self, monkeypatch):
        monkeypatch.delenv("RERANK_API_URL", raising=False)
        docs = [
            SimpleNamespace(page_content="a", metadata={}),
            SimpleNamespace(page_content="b", metadata={}),
        ]
        res = rerank_hits_with_api_or_fallback_sync("q", docs, limit=2)
        assert [d.page_content for d in res] == ["a", "b"]

    def test_sync_rerank_timeout_falls_back_to_original_order(self, monkeypatch):
        docs = [
            SimpleNamespace(page_content="a", metadata={}),
            SimpleNamespace(page_content="b", metadata={}),
        ]
        mock_client = MagicMock()
        mock_client.__enter__ = MagicMock(return_value=mock_client)
        mock_client.__exit__ = MagicMock(return_value=None)
        mock_client.post = MagicMock(side_effect=TimeoutError("timeout"))
        monkeypatch.setattr("httpx.Client", lambda timeout=0.5: mock_client)

        res = rerank_hits_with_api_or_fallback_sync(
            "q", docs, limit=2, api_url="https://api.example.com/v1/rerank"
        )
        assert [d.page_content for d in res] == ["a", "b"]

    def test_bm25_search_corpus_filters_zero_scores(self):
        from app.core.rag.rag_fusion_ranker import bm25_search_corpus

        unrelated = SimpleNamespace(content="住院床位费与护工护理规范", metadata={"heading_path": "u"})
        exact = SimpleNamespace(content="冷门编码 YB9988776 仅限三级医院报销", metadata={"heading_path": "e"})
        hits = bm25_search_corpus("YB9988776", [unrelated, exact], limit=5)
        assert len(hits) == 1
        assert hits[0].metadata["heading_path"] == "e"
        assert hits[0].score > 0

    @pytest.mark.asyncio
    async def test_vector_storage_search_bm25_tenant_isolated(self, tmp_path):
        from app.core.memory.base import MemoryItem
        from app.core.memory.storage.vector import VectorStorage

        storage = VectorStorage(str(tmp_path), embeddings=MagicMock())
        storage.items = [
            MemoryItem(
                content="编码 YB7766554 属于租户A限门诊使用",
                memory_type="semantic",
                metadata={"tenant_id": "tenant_a", "source": "a.md"},
            ),
            MemoryItem(
                content="编码 YB7766554 属于租户B限住院使用",
                memory_type="semantic",
                metadata={"tenant_id": "tenant_b", "source": "b.md"},
            ),
            MemoryItem(
                content="与编码完全无关的通用说明文档",
                memory_type="semantic",
                metadata={"tenant_id": "tenant_a", "source": "c.md"},
            ),
        ]
        res = await storage.search_bm25("YB7766554", limit=5, tenant_id="tenant_a")
        assert len(res) == 1
        assert res[0].metadata["source"] == "a.md"
        assert res[0].score > 0

    @pytest.mark.asyncio
    async def test_rag_tool_merges_independent_bm25_corpus_hits(self, monkeypatch):
        from unittest.mock import AsyncMock
        from app.core.rag.tool import RAGTool

        dense_hit = SimpleNamespace(
            content="常规医保药品合规说明文档",
            score=0.92,
            metadata={"source": "dense.md", "heading_path": "D1"},
        )
        bm25_only_hit = SimpleNamespace(
            content="冷门编码 YB5544332 仅限工伤保险基金支付",
            score=3.5,
            metadata={"source": "bm25.md", "heading_path": "B1"},
        )

        mock_semantic = MagicMock()
        mock_semantic.recall = AsyncMock(return_value=[dense_hit])
        mock_semantic.search_bm25 = AsyncMock(return_value=[bm25_only_hit])
        monkeypatch.setattr("app.core.rag.tool.memory_hub", SimpleNamespace(semantic=mock_semantic))
        monkeypatch.delenv("RERANK_API_URL", raising=False)

        report = await RAGTool().search_knowledge_expanded(
            "YB5544332 支付限制",
            limit=2,
            enable_mqe=False,
            enable_hyde=False,
        )
        mock_semantic.search_bm25.assert_awaited_once()
        assert "YB5544332" in report
        assert "bm25.md" in report

    @pytest.mark.asyncio
    async def test_dashscope_gte_rerank_payload_and_response_parsing(self, monkeypatch):
        from unittest.mock import AsyncMock

        monkeypatch.delenv("RERANK_API_KEY", raising=False)
        monkeypatch.setenv("BAILIAN_API_KEY", "sk-bailian-test")
        monkeypatch.delenv("RERANK_MODEL", raising=False)
        dashscope_url = "https://dashscope.aliyuncs.com/api/v1/services/rerank/text-rerank/text-rerank"

        docs = [
            SimpleNamespace(content="低相关文档", metadata={}),
            SimpleNamespace(content="高相关法条文档", metadata={}),
        ]
        mock_resp = MagicMock()
        mock_resp.raise_for_status = MagicMock()
        mock_resp.json = MagicMock(
            return_value={
                "output": {
                    "results": [
                        {"index": 1, "relevance_score": 0.96},
                        {"index": 0, "relevance_score": 0.12},
                    ]
                }
            }
        )
        mock_client = AsyncMock()
        mock_client.__aenter__ = AsyncMock(return_value=mock_client)
        mock_client.__aexit__ = AsyncMock(return_value=None)
        mock_client.post = AsyncMock(return_value=mock_resp)
        monkeypatch.setattr("httpx.AsyncClient", lambda timeout=0.5: mock_client)

        res = await rerank_hits_with_api_or_fallback(
            "医保查询", docs, limit=2, api_url=dashscope_url
        )
        assert [d.content for d in res] == ["高相关法条文档", "低相关文档"]
        assert res[0].metadata["rerank_score"] == 0.96

        call_kwargs = mock_client.post.call_args.kwargs
        assert call_kwargs["headers"]["Authorization"] == "Bearer sk-bailian-test"
        payload = call_kwargs["json"]
        assert payload["model"] == "gte-rerank"
        assert payload["input"] == {"query": "医保查询", "documents": ["低相关文档", "高相关法条文档"]}
        assert payload["parameters"]["top_n"] == 2

    def test_rerank_timeout_env_and_ppio_key_fallback(self, monkeypatch):
        from app.core.rag.rag_fusion_ranker import _rerank_target_config, _resolve_rerank_timeout

        monkeypatch.delenv("RERANK_TIMEOUT_S", raising=False)
        assert _resolve_rerank_timeout(None) == 0.5
        assert _resolve_rerank_timeout(1.2) == 1.2
        monkeypatch.setenv("RERANK_TIMEOUT_S", "2.0")
        assert _resolve_rerank_timeout(None) == 2.0
        monkeypatch.setenv("RERANK_TIMEOUT_S", "bad")
        assert _resolve_rerank_timeout(None) == 0.5

        monkeypatch.delenv("RERANK_API_KEY", raising=False)
        monkeypatch.delenv("RERANK_MODEL", raising=False)
        monkeypatch.setenv("PPIO_LLM_API_KEY", "sk-ppio-test")
        url, model, headers = _rerank_target_config(
            "https://api.ppio.com/openai/v1/rerank", None, None
        )
        assert url == "https://api.ppio.com/openai/v1/rerank"
        assert model == "baai/bge-reranker-v2-m3"
        assert headers["Authorization"] == "Bearer sk-ppio-test"

    @pytest.mark.asyncio
    async def test_rerank_hits_local_backend_orders_and_falls_back(self, monkeypatch):
        from app.core.rag import rag_fusion_ranker

        monkeypatch.setenv("RERANK_BACKEND", "local")
        monkeypatch.delenv("RERANK_API_URL", raising=False)
        docs = [
            SimpleNamespace(content="普通条文", metadata={"heading_path": "1"}),
            SimpleNamespace(content="高度匹配条文", metadata={"heading_path": "2"}),
            SimpleNamespace(content="无关条文", metadata={"heading_path": "3"}),
        ]

        monkeypatch.setattr(
            rag_fusion_ranker,
            "_score_pairs_local",
            lambda query, texts, model_name=None: [0.12, 0.94, 0.03],
        )
        ranked = await rerank_hits_with_api_or_fallback("查询", docs, limit=2)
        assert [d.content for d in ranked] == ["高度匹配条文", "普通条文"]
        assert ranked[0].metadata["rerank_score"] == pytest.approx(0.94)
        assert ranked[0].metadata["rerank_backend"] == "local"

        # 同步接口同样走本地后端
        ranked_sync = rerank_hits_with_api_or_fallback_sync("查询", docs, limit=2)
        assert [d.content for d in ranked_sync] == ["高度匹配条文", "普通条文"]

        # 本地推理异常时优雅降级到原顺序
        def _boom(*a, **kw):
            raise RuntimeError("local model unavailable")

        monkeypatch.setattr(rag_fusion_ranker, "_score_pairs_local", _boom)
        fallback = await rerank_hits_with_api_or_fallback("查询", docs, limit=2)
        assert [d.content for d in fallback] == ["普通条文", "高度匹配条文"]
