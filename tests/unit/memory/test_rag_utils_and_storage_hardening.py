import typing
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest

from app.core.memory.base import MemoryItem
from app.core.memory.rag_utils import generate_hyde_document, generate_mqe_queries
from app.core.memory.storage.vector import VectorStorage
from app.data.raw_data_sanitizer import RawDataSanitizer


class _DummyEmbeddings:
    def embed_documents(self, texts):
        return [[1.0, 0.0, 0.0, 0.0] for _ in texts]

    def embed_query(self, text):
        return [1.0, 0.0, 0.0, 0.0]


@pytest.mark.asyncio
async def test_generate_mqe_queries_interpolates_n_and_handles_errors():
    mock_resp = SimpleNamespace(content="1. 分解住院\n2. 重复入院\n3. 短间隔再入院")
    with patch("app.core.llm_provider.llm_provider.chat", new_callable=AsyncMock, return_value=mock_resp) as mock_chat:
        queries = await generate_mqe_queries("分解住院排查", n=2)

    assert queries == ["分解住院", "重复入院"]
    system_prompt = mock_chat.await_args.kwargs["messages"][0][1]
    assert "2 个" in system_prompt
    assert "{n}" not in system_prompt

    with patch("app.core.llm_provider.llm_provider.chat", new_callable=AsyncMock, side_effect=RuntimeError("boom")):
        assert await generate_mqe_queries("分解住院排查", n=2) == []


@pytest.mark.asyncio
async def test_generate_hyde_document_handles_errors_without_name_error():
    with patch("app.core.llm_provider.llm_provider.chat", new_callable=AsyncMock, side_effect=RuntimeError("boom")):
        assert await generate_hyde_document("高额住院费用") is None


@pytest.mark.asyncio
async def test_vector_storage_round_trip_uses_json_not_pickle(tmp_path):
    vs = VectorStorage(storage_dir=str(tmp_path), embeddings=_DummyEmbeddings())
    item = MemoryItem(
        content="市一医院分解住院线索",
        memory_type="semantic",
        importance=0.9,
        metadata={"tenant_id": "t_json"},
    )
    await vs.add([item])

    assert (tmp_path / "metadata.json").exists()
    assert not (tmp_path / "metadata.pkl").exists()

    reloaded = VectorStorage(storage_dir=str(tmp_path), embeddings=_DummyEmbeddings())
    assert len(reloaded.items) == 1
    assert reloaded.items[0].content == "市一医院分解住院线索"
    assert reloaded.items[0].metadata["tenant_id"] == "t_json"


def test_raw_data_sanitizer_extract_scan_boundary_type_hints_resolve():
    hints = typing.get_type_hints(RawDataSanitizer.extract_scan_boundary)
    assert "return" in hints


@pytest.mark.asyncio
async def test_generate_mqe_strips_chinese_query_prefixes_and_handles_timeout():
    import asyncio

    mock_resp = SimpleNamespace(content="查询1：分解住院\n查询 2: 挂床住院\n3、重复结算")
    with patch("app.core.llm_provider.llm_provider.chat", new_callable=AsyncMock, return_value=mock_resp):
        queries = await generate_mqe_queries("拆分住院", n=3)

    assert queries == ["分解住院", "挂床住院", "重复结算"]
    # 验证 MQE 软硬双限（Prompt 约束 + max_tokens 物理上限）
    mock_resp_check = SimpleNamespace(content="分解住院")
    with patch("app.core.llm_provider.llm_provider.chat", new_callable=AsyncMock, return_value=mock_resp_check) as mock_chat:
        await generate_mqe_queries("拆分住院", n=2)
    assert mock_chat.await_args.kwargs["max_tokens"] == 128
    assert "25 字" in mock_chat.await_args.kwargs["messages"][0][1]

    async def _slow_chat(**_kwargs):
        await asyncio.sleep(0.2)
        return mock_resp

    with patch("app.core.llm_provider.llm_provider.chat", side_effect=_slow_chat):
        assert await generate_mqe_queries("拆分住院", n=3, timeout=0.02) == []


@pytest.mark.asyncio
async def test_generate_hyde_uses_planner_light_and_handles_timeout():
    import asyncio

    mock_resp = SimpleNamespace(content="违规事实描述段落")
    with patch("app.core.llm_provider.llm_provider.chat", new_callable=AsyncMock, return_value=mock_resp) as mock_chat:
        doc = await generate_hyde_document("高额住院费用")

    assert doc == "违规事实描述段落"
    assert mock_chat.await_args.kwargs["role"] == "planner_light"
    assert mock_chat.await_args.kwargs["max_tokens"] == 200
    assert "100 字" in mock_chat.await_args.kwargs["messages"][0][1]

    async def _slow_chat(**_kwargs):
        await asyncio.sleep(0.2)
        return mock_resp

    with patch("app.core.llm_provider.llm_provider.chat", side_effect=_slow_chat):
        assert await generate_hyde_document("高额住院费用", timeout=0.02) is None


@pytest.mark.asyncio
async def test_rag_tool_search_expanded_runs_concurrently_and_degrades():
    import asyncio
    from app.core.rag.tool import RAGTool

    events = []
    recall_calls = []

    async def _fake_mqe(query, **_kwargs):
        events.append("mqe_start")
        await asyncio.sleep(0.03)
        events.append("mqe_end")
        return ["扩展查询A"]

    async def _fake_hyde(query, **_kwargs):
        events.append("hyde_start")
        await asyncio.sleep(0.03)
        events.append("hyde_end")
        return "假设段落H"

    async def _fake_recall(q, limit=5):
        recall_calls.append((q, limit))
        if q == "扩展查询A":
            raise RuntimeError("transient vector error")
        return [MemoryItem(content=f"hit:{q}", memory_type="semantic", score=0.8)]

    tool = RAGTool()
    with (
        patch("app.core.memory.rag_utils.generate_mqe_queries", side_effect=_fake_mqe),
        patch("app.core.memory.rag_utils.generate_hyde_document", side_effect=_fake_hyde),
        patch("app.core.rag.tool.memory_hub.semantic.recall", side_effect=_fake_recall),
        patch(
            "app.core.rag.rag_fusion_ranker.rerank_hits_with_api_or_fallback",
            new_callable=AsyncMock,
            side_effect=lambda query, candidates, limit: candidates[:limit],
        ),
    ):
        report = await tool.search_knowledge_expanded("原始问题", limit=5)

    # MQE 与 HyDE 均在对方结束前启动，证明并发执行
    assert events.index("hyde_start") < events.index("mqe_end")
    assert len(recall_calls) == 3
    assert all(lim == 15 for _, lim in recall_calls)
    assert "hit:原始问题" in report
    assert "hit:假设段落H" in report
