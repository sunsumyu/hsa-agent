"""
app/core/rag/tool.py
====================
[V4.6] 企业级 RAG 专家知识库工具
提供多模态文档载入、结构化检索与知识管理能力。
"""

import asyncio
import os
from typing import List, Dict, Any, Optional
from loguru import logger
from app.core.memory import memory_hub
from app.core.memory.rag_utils import approx_token_len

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
        candidate_pool_multiplier: int = 3
    ) -> str:
        """
        [V4.6] 扩展检索框架 (MQE + HyDE)
        通过生成多维度查询扩展，大幅提升复杂审计场景下的召回率。
        """
        from app.core.memory.rag_utils import generate_mqe_queries, generate_hyde_document, preprocess_markdown_for_embedding
        from app.core.rag.rag_fusion_ranker import (
            bm25_rank_hits,
            rrf_fuse_ranked_lists,
            rerank_hits_with_api_or_fallback,
            render_rag_report,
        )
        
        # 1. 并发构造扩展查询列表 (MQE + HyDE 并行，单路异常不影响其他路)
        expansions = [query]
        expansion_tasks = []
        if enable_mqe:
            expansion_tasks.append(("mqe", generate_mqe_queries(query)))
        if enable_hyde:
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

        # 去重
        expansions = list(dict.fromkeys(expansions))
        logger.info(f"🔍 [RAGTool] 执行扩展检索，查询数: {len(expansions)}")

        # 2. 多路 Dense 并发粗排召回 (保序汇总，单路失败降级跳过)
        pool_limit = limit * candidate_pool_multiplier
        clean_queries = [preprocess_markdown_for_embedding(q) for q in expansions]
        recall_results = await asyncio.gather(
            *(memory_hub.semantic.recall(cq, limit=pool_limit) for cq in clean_queries),
            return_exceptions=True,
        )
        dense_ranked_lists = []
        all_hits = []
        for idx, hits in enumerate(recall_results):
            if isinstance(hits, Exception):
                logger.warning(f"⚠️ [RAGTool] 第 {idx + 1} 路 Dense 召回失败降级: {hits}")
                continue
            if hits:
                dense_ranked_lists.append(hits)
                all_hits.extend(hits)

        if not all_hits:
            return render_rag_report([], expansion_count=len(expansions))

        # 3. BM25 稀疏打分通道 + RRF (k=60) 倒数秩融合截取精排候选池
        bm25_ranked = bm25_rank_hits(query, all_hits)
        rrf_pool_limit = max(limit * 2, 20)
        rrf_candidates = rrf_fuse_ranked_lists(
            ranked_lists=[*dense_ranked_lists, bm25_ranked],
            k=60,
            limit=rrf_pool_limit,
        )

        # 4. 精排阶段：线上 Rerank API 优先，未配置或超时自动降级回 RRF 顺序
        final_hits = await rerank_hits_with_api_or_fallback(
            query=query,
            candidates=rrf_candidates,
            limit=limit,
        )
        return render_rag_report(final_hits, expansion_count=len(expansions))

    def _extract_content(self, path: str) -> str:
        """[Backward Compatibility] 委托深模块"""
        from app.core.rag.rag_fusion_ranker import extract_file_content
        return extract_file_content(path)

# 全局单例
rag_tool = RAGTool()
