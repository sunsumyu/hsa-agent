"""
app/core/rag/rag_pdf_adapter.py
===============================
上游文档向量化底座（rag-pdf-project）与下游多领域推理引擎（argus-agent）的统一适配深模块。

职责：
1. 将 rag-pdf-project Retriever 返回的 dict 切片标准化为 MemoryItem；
2. 提供与 SemanticMemory 兼容的异步 recall() / search_bm25() 接口，供 RAGTool 与各领域 Agent 共用；
3. 复用 app.core.memory.rag_utils (MQE/HyDE) 与 rag_fusion_ranker (RRF/Rerank) 统一查询增强链路。
"""

from __future__ import annotations

import asyncio
import importlib
import os
import sys
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple

from loguru import logger

from app.core.memory.base import MemoryItem


def _default_project_root() -> Path:
    env_root = os.getenv("RAG_PDF_PROJECT_ROOT", "").strip()
    if env_root:
        return Path(env_root)
    return Path(__file__).resolve().parents[4] / "rag-pdf-project"


def rag_pdf_hit_to_memory_item(
    hit: Dict[str, Any],
    *,
    default_source_type: str = "rag_pdf",
) -> MemoryItem:
    """将 rag-pdf-project 返回的 dict 检索结果归一化为 MemoryItem。"""
    if isinstance(hit, MemoryItem):
        return hit

    nested_meta = hit.get("metadata") if isinstance(hit.get("metadata"), dict) else {}
    meta: Dict[str, Any] = dict(nested_meta)

    for key in (
        "chunk_id",
        "source",
        "page_num",
        "page_num_accurate",
        "hierarchy_path",
        "heading_path",
        "doc_title",
        "category",
        "doc_domain",
        "chapter",
        "article",
        "section_type",
        "enactment_date",
        "amendment_date",
        "parse_method",
    ):
        if key not in meta and hit.get(key) is not None:
            meta[key] = hit[key]

    if not meta.get("heading_path"):
        meta["heading_path"] = (
            meta.get("hierarchy_path")
            or meta.get("doc_title")
            or meta.get("source")
            or "ROOT"
        )
    meta.setdefault("source_type", default_source_type)

    text = hit.get("content")
    if text is None:
        text = hit.get("text", "")
    try:
        score = float(hit.get("score", 0.0) or 0.0)
    except (TypeError, ValueError):
        score = 0.0

    return MemoryItem(
        content=str(text or ""),
        memory_type="semantic",
        importance=0.9,
        score=score,
        metadata=meta,
    )


class RagPdfIndexAdapter:
    """rag-pdf-project 物理索引的异步检索适配器（兼容 SemanticMemory & RAGTool 接口）。"""

    def __init__(
        self,
        index_dir: Optional[str | Path] = None,
        output_dir: Optional[str | Path] = None,
        project_root: Optional[str | Path] = None,
        retriever: Any = None,
    ):
        self._project_root = Path(project_root) if project_root else _default_project_root()

        if index_dir is not None:
            self._index_dir = Path(index_dir)
        elif os.getenv("RAG_PDF_INDEX_DIR", "").strip():
            self._index_dir = Path(os.environ["RAG_PDF_INDEX_DIR"].strip())
        else:
            law_idx = self._project_root / "data" / "law_rag_index"
            self._index_dir = law_idx if law_idx.exists() else (self._project_root / "data" / "rag_index")

        if output_dir is not None:
            self._output_dir = Path(output_dir)
        elif os.getenv("RAG_PDF_OUTPUT_DIR", "").strip():
            self._output_dir = Path(os.environ["RAG_PDF_OUTPUT_DIR"].strip())
        else:
            law_out = self._project_root / "data" / "law_processed_pm"
            self._output_dir = law_out if law_out.exists() else (self._project_root / "data" / "processed_pm")

        self._retriever = retriever
        self._index_loaded = retriever is not None
        self._registry_meta: Optional[Dict[str, Dict[str, Any]]] = None

    def _ensure_registry_meta(self) -> Dict[str, Dict[str, Any]]:
        if self._registry_meta is None:
            retriever_reg = getattr(self._retriever, "_law_registry", None) if self._retriever is not None else None
            if isinstance(retriever_reg, dict) and retriever_reg:
                self._registry_meta = retriever_reg
                return self._registry_meta
            from app.core.rag.law_metadata_guard import load_or_build_law_registry_meta

            meta_path = self._index_dir / "law_registry_meta.json"
            records = getattr(self._retriever, "chunks", None) if self._retriever is not None else None
            self._registry_meta = load_or_build_law_registry_meta(meta_path, records=records)
        return self._registry_meta

    def build_pipeline_hooks(
        self,
        query: str,
        *,
        enable_legal_guard: bool = True,
        as_of_date: Optional[str] = None,
    ) -> Tuple[Optional[Callable[[List[Any]], List[Any]]], Optional[Callable[[List[Any]], List[Any]]]]:
        """构造现行时效过滤与部门法软加权钩子，供共享检索管道调用。"""
        if not enable_legal_guard:
            return None, None
        meta = self._ensure_registry_meta()
        if not meta:
            return None, None
        from app.core.rag.law_metadata_guard import (
            apply_legal_branch_rerank_adjustment,
            filter_active_legal_hits,
        )

        return (
            lambda hits: filter_active_legal_hits(hits, meta, as_of_date=as_of_date, query=query),
            lambda hits: apply_legal_branch_rerank_adjustment(hits, query, meta),
        )

    def _ensure_retriever(self) -> Any:
        if self._retriever is None:
            root_str = str(self._project_root)
            if root_str not in sys.path:
                sys.path.insert(0, root_str)
            mod = importlib.import_module("python.rag.retriever")
            retriever_cls = getattr(mod, "Retriever")

            agg_chunks = self._output_dir / "agg" / "chunks.jsonl"
            fallback_chunks = self._index_dir / "chunks.json"
            chunks_file = agg_chunks if agg_chunks.exists() else fallback_chunks
            self._retriever = retriever_cls(chunks_file=chunks_file, index_dir=self._index_dir)

        if not self._index_loaded and hasattr(self._retriever, "build_index"):
            self._retriever.build_index(force=False)
            self._index_loaded = True
        return self._retriever

    async def recall(
        self,
        query: str,
        limit: int = 15,
        *,
        source_filter: Optional[str] = None,
    ) -> List[MemoryItem]:
        """纯语义（Dense 余弦）检索，返回标准化 MemoryItem 列表。"""
        retriever = self._ensure_retriever()
        raw_hits = await asyncio.to_thread(
            retriever.search_semantic,
            query,
            top_k=limit,
            source_filter=source_filter,
        )
        return [rag_pdf_hit_to_memory_item(h) for h in (raw_hits or [])]

    async def search_bm25(
        self,
        query: str,
        limit: int = 15,
        *,
        source_filter: Optional[str] = None,
    ) -> List[MemoryItem]:
        """全量词法（TF-IDF 稀疏）检索，返回标准化 MemoryItem 列表。"""
        retriever = self._ensure_retriever()
        raw_hits = await asyncio.to_thread(
            retriever.search,
            query,
            top_k=limit,
            source_filter=source_filter,
        )
        return [rag_pdf_hit_to_memory_item(h) for h in (raw_hits or [])]

    async def search_hybrid_expanded(
        self,
        query: str,
        *,
        limit: int = 5,
        enable_bm25: bool = True,
        enable_mqe: bool = True,
        enable_hyde: bool = True,
        mqe_queries: Optional[Sequence[str]] = None,
        hyde_doc: Optional[str] = None,
        candidate_pool_multiplier: int = 3,
        source_filter: Optional[str] = None,
        use_rerank_api: bool = True,
        enable_legal_guard: bool = True,
        as_of_date: Optional[str] = None,
    ) -> List[MemoryItem]:
        """委托共享检索编排管道 `retrieve_hybrid_expanded_hits`，避免多领域重复维护两套流水线。"""
        from app.core.rag.tool import retrieve_hybrid_expanded_hits

        if enable_legal_guard and self._retriever is None:
            self._ensure_retriever()
        cand_filter_fn, post_rerank_fn = self.build_pipeline_hooks(
            query,
            enable_legal_guard=enable_legal_guard,
            as_of_date=as_of_date,
        )
        hits, _ = await retrieve_hybrid_expanded_hits(
            query,
            backend=self,
            limit=limit,
            enable_bm25=enable_bm25,
            enable_mqe=enable_mqe,
            enable_hyde=enable_hyde,
            mqe_queries=mqe_queries,
            hyde_doc=hyde_doc,
            candidate_pool_multiplier=candidate_pool_multiplier,
            source_filter=source_filter,
            use_rerank_api=use_rerank_api,
            candidate_filter_fn=cand_filter_fn,
            post_rerank_fn=post_rerank_fn,
        )
        return hits


__all__ = ["RagPdfIndexAdapter", "rag_pdf_hit_to_memory_item"]
