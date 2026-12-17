"""
app/core/rag/tool.py
====================
[V4.6] 企业级 RAG 专家知识库工具
提供多模态文档载入、结构化检索与知识管理能力。
"""

import asyncio
import os
import re
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple
from loguru import logger
from app.core.memory import memory_hub
from app.core.memory.rag_utils import approx_token_len

_EXACT_LAW_RE = re.compile(r"《([^》]{2,40})》")
_EXACT_ARTICLE_RE = re.compile(r"(第[一二三四五六七八九十百千万零〇0-9]+条)")


def _should_skip_remote_rerank(query: str, candidates: List[Any]) -> bool:
    """高置信度快轨：仅当精确法名+条号已命中 Top-1 时跳过远程 Rerank，零精度回撤。"""
    if len(candidates) <= 1:
        return True
    from app.core.rag.rag_fusion_ranker import _get_item_metadata

    top1 = candidates[0]
    top1_meta = _get_item_metadata(top1)
    top1_src = str(top1_meta.get("source") or "")
    top1_txt = str(top1.get("content") or top1.get("text") or "" if isinstance(top1, dict) else getattr(top1, "content", "") or "")

    law_m = _EXACT_LAW_RE.search(query or "")
    art_m = _EXACT_ARTICLE_RE.search(query or "")
    if law_m and art_m:
        law_name = law_m.group(1).lstrip("中华人民共和国").strip() or law_m.group(1)
        if law_name in top1_src and art_m.group(1) in top1_txt:
            return True
    return False


async def _expand_retrieval_queries(
    query: str,
    *,
    enable_mqe: bool,
    enable_hyde: bool,
    mqe_queries: Optional[Sequence[str]],
    hyde_doc: Optional[str],
) -> List[str]:
    """并发构造去重后的扩展查询列表（原词 + MQE + HyDE）。"""
    from app.core.memory.rag_utils import generate_hyde_document, generate_mqe_queries

    expansions: List[str] = [query]
    if mqe_queries is not None and enable_mqe:
        expansions.extend(q for q in mqe_queries if q)
    if hyde_doc and enable_hyde:
        expansions.append(hyde_doc)

    expansion_tasks = []
    if enable_mqe and mqe_queries is None:
        expansion_tasks.append(("mqe", generate_mqe_queries(query)))
    if enable_hyde and not hyde_doc:
        expansion_tasks.append(("hyde", generate_hyde_document(query)))
    if expansion_tasks:
        task_results = await asyncio.gather(
            *(coro for _, coro in expansion_tasks),
            return_exceptions=True,
        )
        for (kind, _), res in zip(expansion_tasks, task_results):
            if isinstance(res, Exception):
                logger.warning(f"⚠️ [RAGTool] {kind.upper()} 扩展异常降级: {res}")
                continue
            if kind == "mqe" and res:
                expansions.extend(res)
            elif kind == "hyde" and res:
                expansions.append(res)

    return list(dict.fromkeys(expansions))


async def _collect_hybrid_candidates(
    query: str,
    expansions: List[str],
    *,
    backend: Any,
    pool_limit: int,
    enable_bm25: bool,
    source_filter: Optional[str],
) -> Tuple[List[List[Any]], List[Any], List[Any]]:
    """并发执行多路 Dense 与全量独立词法检索，容错汇总结果。"""
    from app.core.memory.rag_utils import preprocess_markdown_for_embedding

    clean_queries = [preprocess_markdown_for_embedding(q) for q in expansions]
    recall_kwargs = {"source_filter": source_filter} if source_filter is not None else {}

    bm25_search_fn = getattr(backend, "search_bm25", None) if enable_bm25 else None
    dense_tasks = [backend.recall(cq, limit=pool_limit, **recall_kwargs) for cq in clean_queries]
    if callable(bm25_search_fn):
        recall_results = await asyncio.gather(
            *dense_tasks,
            bm25_search_fn(query, limit=pool_limit, **recall_kwargs),
            return_exceptions=True,
        )
        dense_results = recall_results[:-1]
        bm25_corpus_res = recall_results[-1]
    else:
        dense_results = await asyncio.gather(*dense_tasks, return_exceptions=True)
        bm25_corpus_res = None

    dense_ranked_lists: List[List[Any]] = []
    all_hits: List[Any] = []
    for idx, hits in enumerate(dense_results):
        if isinstance(hits, Exception):
            logger.warning(f"⚠️ [RAGTool] 第 {idx + 1} 路 Dense 召回失败降级: {hits}")
            continue
        if hits:
            dense_ranked_lists.append(hits)
            all_hits.extend(hits)

    bm25_corpus_hits: List[Any] = []
    if isinstance(bm25_corpus_res, Exception):
        logger.warning(f"⚠️ [RAGTool] 全量词法召回失败，回退至候选池重排: {bm25_corpus_res}")
    elif bm25_corpus_res:
        bm25_corpus_hits = list(bm25_corpus_res)
        all_hits.extend(bm25_corpus_hits)

    return dense_ranked_lists, bm25_corpus_hits, all_hits


def _should_trigger_slow_rescue(hits: List[Any], use_rerank_api: bool, auto_slow_fallback: bool) -> bool:
    """仅当已启用精排、Top-1 归一化得分落入 [0, threshold) 低置信区间时触发单次要素抽取自救。"""
    if not (use_rerank_api and auto_slow_fallback and hits):
        return False
    from app.core.rag.rag_fusion_ranker import _get_item_metadata

    raw_score = _get_item_metadata(hits[0]).get("rerank_score")
    if raw_score is None:
        return False
    try:
        score = float(raw_score)
        threshold = float(os.getenv("RERANK_SLOW_FALLBACK_THRESHOLD", "0.15"))
    except (TypeError, ValueError):
        return False
    return 0.0 <= score <= 1.0 and score < threshold


async def _rescue_hits_with_legal_intents(
    query: str,
    *,
    fast_candidates: List[Any],
    backend: Any,
    pool_limit: int,
    rerank_limit: int,
    enable_bm25: bool,
    source_filter: Optional[str],
    candidate_filter_fn: Optional[Callable[[List[Any]], List[Any]]],
) -> Optional[List[Any]]:
    from app.core.memory.rag_utils import extract_legal_search_intents
    from app.core.rag.rag_fusion_ranker import (
        bm25_rank_hits,
        rerank_hits_with_api_or_fallback,
        rrf_fuse_ranked_lists,
    )

    try:
        intents = await extract_legal_search_intents(query)
    except Exception as e:
        logger.warning(f"⚠️ [RAGTool] 低分要素抽取异常，保留快轨结果: {e}")
        return None
    if not intents:
        return None

    rescue_lists, rescue_bm25, rescue_all = await _collect_hybrid_candidates(
        intents[0],
        intents,
        backend=backend,
        pool_limit=pool_limit,
        enable_bm25=enable_bm25,
        source_filter=source_filter,
    )
    if not rescue_all:
        return None

    merged_lists = list(rescue_lists)
    if enable_bm25:
        merged_lists.append(rescue_bm25 if rescue_bm25 else bm25_rank_hits(intents[0], rescue_all))
    if fast_candidates:
        merged_lists.append(fast_candidates)
    if callable(candidate_filter_fn):
        merged_lists = [candidate_filter_fn(lst) for lst in merged_lists if lst]

    fused = rrf_fuse_ranked_lists(ranked_lists=merged_lists, k=60, limit=max(rerank_limit, 10))
    if callable(candidate_filter_fn):
        fused = candidate_filter_fn(fused)
    if not fused:
        return None
    return await rerank_hits_with_api_or_fallback(query=intents[0], candidates=fused, limit=rerank_limit)


async def retrieve_hybrid_expanded_hits(
    query: str,
    *,
    backend: Any = None,
    limit: int = 5,
    enable_bm25: bool = True,
    enable_mqe: bool = True,
    enable_hyde: bool = True,
    mqe_queries: Optional[Sequence[str]] = None,
    hyde_doc: Optional[str] = None,
    candidate_pool_multiplier: int = 3,
    source_filter: Optional[str] = None,
    use_rerank_api: bool = True,
    auto_slow_fallback: bool = True,
    auto_skip_rerank: bool = True,
    candidate_filter_fn: Optional[Callable[[List[Any]], List[Any]]] = None,
    post_rerank_fn: Optional[Callable[[List[Any]], List[Any]]] = None,
) -> Tuple[List[Any], int]:
    """统一多路检索编排管道：MQE/HyDE → Dense + 可选词法(BM25/TF-IDF) → RRF → Rerank API 降级。

    医保库（SemanticMemory）与法律库（RagPdfIndexAdapter）共用此唯一实现，禁止在下游另写一套编排。
    返回 `(final_hits, expansion_count)`。
    """
    from app.core.rag.rag_fusion_ranker import (
        bm25_rank_hits,
        rerank_hits_with_api_or_fallback,
        rrf_fuse_ranked_lists,
    )

    expansions = await _expand_retrieval_queries(
        query,
        enable_mqe=enable_mqe,
        enable_hyde=enable_hyde,
        mqe_queries=mqe_queries,
        hyde_doc=hyde_doc,
    )
    logger.info(f"🔍 [RAGTool] 执行扩展检索，查询数: {len(expansions)}")

    active_backend = backend or memory_hub.semantic
    pool_limit = max(limit * candidate_pool_multiplier, 15)
    dense_ranked_lists, bm25_corpus_hits, all_hits = await _collect_hybrid_candidates(
        query,
        expansions,
        backend=active_backend,
        pool_limit=pool_limit,
        enable_bm25=enable_bm25,
        source_filter=source_filter,
    )
    if not all_hits:
        return [], len(expansions)

    ranked_lists = list(dense_ranked_lists)
    if enable_bm25:
        ranked_lists.append(bm25_corpus_hits if bm25_corpus_hits else bm25_rank_hits(query, all_hits))

    if callable(candidate_filter_fn):
        ranked_lists = [candidate_filter_fn(lst) for lst in ranked_lists if lst]

    rrf_pool_limit = max(limit * 2, 10)
    if len(ranked_lists) == 1:
        candidates = ranked_lists[0][:rrf_pool_limit]
    else:
        candidates = rrf_fuse_ranked_lists(ranked_lists=ranked_lists, k=60, limit=rrf_pool_limit)

    if callable(candidate_filter_fn):
        candidates = candidate_filter_fn(candidates)

    rerank_limit = max(limit, min(len(candidates), max(limit * 2, 10))) if callable(post_rerank_fn) else limit
    if not use_rerank_api or (auto_skip_rerank and _should_skip_remote_rerank(query, candidates)):
        final_hits = candidates[:rerank_limit]
    else:
        final_hits = await rerank_hits_with_api_or_fallback(query=query, candidates=candidates, limit=rerank_limit)
        if not (enable_mqe or enable_hyde) and _should_trigger_slow_rescue(
            final_hits, use_rerank_api=use_rerank_api, auto_slow_fallback=auto_slow_fallback
        ):
            rescued = await _rescue_hits_with_legal_intents(
                query,
                fast_candidates=candidates,
                backend=active_backend,
                pool_limit=pool_limit,
                rerank_limit=rerank_limit,
                enable_bm25=enable_bm25,
                source_filter=source_filter,
                candidate_filter_fn=candidate_filter_fn,
            )
            if rescued:
                final_hits = rescued

    if callable(post_rerank_fn):
        final_hits = post_rerank_fn(final_hits)
    return final_hits[:limit], len(expansions)

class RAGTool:
    """
    RAG 工具集：负责将静态文档转化为 Agent 可调用的动态知识。
    """
    
    def __init__(self, knowledge_base_path: str = "data/knowledge_base"):
        self.kb_path = knowledge_base_path
        os.makedirs(self.kb_path, exist_ok=True)
        logger.info(f"🚀 [RAGTool] 知识库已挂载: {self.kb_path}")

    async def add_document(self, file_path: str, importance: float = 0.9) -> Dict[str, Any]:
        """
        [V4.6] 多模态文档注入接口
        1. 自动转换格式 (PDF/Office -> Markdown)
        2. 结构化分块 (Heading-Aware)
        3. 注入语义记忆
        """
        if not os.path.exists(file_path):
            return {"status": "ERROR", "message": f"文件不存在: {file_path}"}
        
        doc_name = os.path.basename(file_path)
        
        try:
            from app.core.rag.rag_fusion_ranker import extract_file_content
            content = extract_file_content(file_path)
            
            if not content.strip():
                return {"status": "ERROR", "message": "文档解析结果为空，可能格式不受支持或文件已加密。"}
            
            # 2. 注入语义记忆 (内部执行分块)
            await memory_hub.semantic.learn_document(
                text=content,
                doc_name=doc_name,
                importance=importance
            )
            
            return {
                "status": "SUCCESS",
                "document": doc_name,
                "approx_tokens": approx_token_len(content),
                "message": f"文档 '{doc_name}' 已成功索引至语义知识库。"
            }
            
        except Exception as e:
            logger.error(f"❌ [RAGTool] 文档入库失败: {e}")
            return {"status": "ERROR", "message": str(e)}

    async def search_knowledge(self, query: str, limit: int = 5) -> str:
        """基础语义检索 (Backward compatibility)"""
        return await self.search_knowledge_expanded(query, limit=limit, enable_mqe=False, enable_hyde=False)

    async def search_knowledge_expanded(
        self,
        query: str,
        limit: int = 5,
        enable_mqe: bool = True,
        enable_hyde: bool = True,
        candidate_pool_multiplier: int = 3,
        semantic_backend: Any = None,
    ) -> str:
        """
        [V4.6] 扩展检索框架 (MQE + HyDE)
        通过生成多维度查询扩展，大幅提升复杂审计场景下的召回率。
        """
        from app.core.rag.rag_fusion_ranker import render_rag_report

        hook_builder = getattr(semantic_backend, "build_pipeline_hooks", None)
        cand_filter_fn, post_rerank_fn = hook_builder(query) if callable(hook_builder) else (None, None)

        final_hits, expansion_count = await retrieve_hybrid_expanded_hits(
            query,
            backend=semantic_backend,
            limit=limit,
            enable_bm25=True,
            enable_mqe=enable_mqe,
            enable_hyde=enable_hyde,
            candidate_pool_multiplier=candidate_pool_multiplier,
            use_rerank_api=True,
            candidate_filter_fn=cand_filter_fn,
            post_rerank_fn=post_rerank_fn,
        )
        return render_rag_report(final_hits, expansion_count=expansion_count)

    def _extract_content(self, path: str) -> str:
        """[Backward Compatibility] 委托深模块"""
        from app.core.rag.rag_fusion_ranker import extract_file_content
        return extract_file_content(path)

# 全局单例
rag_tool = RAGTool()
