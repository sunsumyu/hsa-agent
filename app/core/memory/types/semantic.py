"""
app/core/memory/types/semantic.py
=================================
[V177.3] 语义记忆层 (Semantic Memory Type) - 知识检索专家
"""

from typing import List, Any, Optional, Dict
import hashlib
import os
import json
from loguru import logger
from app.core.memory.base import MemoryItem
from app.core.memory.storage.vector import VectorStorage
from app.infra.neo4j_manager import field_kg

def _build_semantic_chunk_item(
    idx: int,
    doc_name: str,
    chunk: Dict[str, Any],
    importance: float,
) -> MemoryItem:
    """将结构化切分结果装配为带完整溯源元数据的 MemoryItem。"""
    from app.core.memory.rag_utils import preprocess_markdown_for_embedding
    from app.core.rag.citation_ledger import extract_law_and_article, make_content_hash

    raw_content = str(chunk.get("content") or "")
    processed_content = preprocess_markdown_for_embedding(raw_content)
    heading_path = str(chunk.get("heading_path") or "ROOT")
    law_title, article_num = extract_law_and_article(f"{heading_path} {raw_content}", doc_name)
    doc_id = hashlib.sha256(doc_name.encode("utf-8")).hexdigest()[:12]
    metadata: Dict[str, Any] = {
        "doc_id": doc_id,
        "source": doc_name,
        "chunk_index": idx,
        "heading_path": heading_path,
        "law_title": law_title,
        "article_num": article_num,
        "content_hash": make_content_hash(processed_content),
        "tokens": chunk.get("tokens", 0),
        "raw_len": len(raw_content),
        "ingestion_type": "rag_structured",
    }
    if chunk.get("page_num") is not None:
        metadata["page_num"] = chunk["page_num"]
    if chunk.get("end_page") is not None:
        metadata["end_page"] = chunk["end_page"]
        metadata["is_cross_page"] = bool(chunk.get("is_cross_page"))

    return MemoryItem(
        content=processed_content,
        memory_type="semantic",
        importance=importance,
        metadata=metadata,
    )


class MetadataMappingLayer:
    """[V110.0] 企业级“语义—物理”映射层：解决业务术语混淆及字段幻觉 (SSOT)"""
    def __init__(self, kb_path: Optional[str] = None):
        self.kb_path = kb_path
        self.ontology = self._load_ontology()

    def _load_ontology(self) -> dict:
        """从已启用域注册的知识库动态加载本体配置"""
        path = self.kb_path
        if path is None:
            from cores.domains.registry import DomainRegistry

            resolved = DomainRegistry.collect_config_path("semantic_kb_path")
            path = str(resolved) if resolved is not None else None
        try:
            if path and os.path.exists(path):
                with open(path, 'r', encoding='utf-8') as f:
                    data = json.load(f)
                    return data.get("ontology", {})
        except Exception as e:
            logger.error(f"加载知识库失败: {e}")
        return {}

    def detect(self, text: str) -> str:
        """识别关键词（支持多候选词/拆分）并返回格式化避坑指南"""
        guides = []
        for term, meta in self.ontology.items():
            sub_terms = term.split('/')
            if any(st in text for st in sub_terms if st):
                guides.append(f"### 💡 {term} 业务避坑指南\n- **物理映射建议**: {meta['physical']}\n- **风险提示**: {meta.get('caveats', '无')}")
        return "\n\n".join(guides)

class SemanticMemory:
    """
    语义记忆：负责知识检索、HyDE 增强以及知识对齐。
    """
    def __init__(self, storage: VectorStorage):
        self.storage = storage

    async def _generate_hyde_context(self, query: str, config: Any = None) -> str:
        """[HyDE] 委托 rag_utils 单一事实源生成假设性审计口径 (共享 planner_light 与超时兜底)"""
        from app.core.memory.rag_utils import generate_hyde_document

        doc = await generate_hyde_document(query, config=config)
        return doc or ""

    @staticmethod
    def _should_use_hyde(query: str, use_hyde: Optional[bool]) -> bool:
        """动态判定是否触发 HyDE：显式参数优先，自动模式下跳过短词/纯标识符查询以降低延迟"""
        if use_hyde is not None:
            return use_hyde
        import re
        q = (query or "").strip()
        if len(q) < 15:
            return False
        if re.fullmatch(r"[A-Za-z0-9_.\-]+", q):
            return False
        return True

    async def recall(
        self,
        query: str,
        limit: int = 12,
        use_hyde: bool = False,
        config: Any = None,
        tenant_id: str = "default",
        storage: Optional[VectorStorage] = None,
    ) -> List[MemoryItem]:
        """
        语义召回核心：默认纯检索（零隐式 LLM 调用），仅在显式 use_hyde=True 时触发 HyDE 增强。
        """
        search_query = query
        if use_hyde:
            logger.info(f"🧠 [SemanticMemory] 启动 HyDE 推理增强...")
            hyde_context = await self._generate_hyde_context(query, config)
            if hyde_context:
                search_query = f"{query} {hyde_context}"
                logger.info(f"🔍 [SemanticMemory] 混合查询载荷 (前50字): {search_query[:50]}...")
        
        # 1. 向量召回 (按调用方 limit 动态分配向量召回与图谱补齐坑位，保留最多 5 个图谱位)
        effective_limit = max(int(limit), 1)
        kg_reserve = min(5, max(effective_limit // 3, 1)) if effective_limit >= 3 else 0
        vec_limit = effective_limit - kg_reserve

        target_storage = storage or self.storage
        results = await target_storage.search(search_query, limit=vec_limit, tenant_id=tenant_id)
        
        # 2. [V178.9] 图谱增强：补齐确定性语义断层
        # 针对医保高频词（妇科、性别、团伙等）进行实体扩张
        keywords = ["性别", "妇科", "产科", "团伙", "共用", "重复"]
        expanded_canonicals = []
        for kw in keywords:
            if kw in query:
                # 从图谱注册表中拉取关联字段
                for entry in field_kg._registry:
                    desc = entry.get("desc", "").lower()
                    if kw in desc:
                        expanded_canonicals.append(entry["canonical"])
        
        # 3. 合并与去重 (总上限严格受 effective_limit 控制)
        existing_canonicals = {r.metadata.get("canonical") for r in results if r.metadata.get("canonical")}
        unique_extras = [ec for ec in expanded_canonicals if ec not in existing_canonicals]
        
        # 补齐逻辑：如果图谱发现了缺失的核心字段，构造虚拟 MemoryItem 注入
        for extra in unique_extras[:kg_reserve]:
            # 查找原始条目以获取描述
            full_entry = next((e for e in field_kg._registry if e["canonical"] == extra), None)
            if full_entry:
                results.append(MemoryItem(
                    content=f"字段: {extra} | 描述: {full_entry.get('desc')}",
                    memory_type="semantic",
                    importance=1.0,
                    metadata={"canonical": extra, "source": "knowledge_graph", "importance": 1.0}
                ))

        return results[:effective_limit]

    async def search_bm25(
        self,
        query: str,
        limit: int = 15,
        tenant_id: str = "default",
        storage: Optional[VectorStorage] = None,
    ) -> List[MemoryItem]:
        """全量语料独立 BM25 稀疏召回（独立于 Dense 通道，弥补冷门编码/专名漏召回）。"""
        target_storage = storage or self.storage
        bm25_fn = getattr(target_storage, "search_bm25", None)
        if not callable(bm25_fn):
            return []
        return await bm25_fn(query, limit=max(int(limit), 1), tenant_id=tenant_id)

    async def learn(self, content: str, topic: str = "general", importance: float = 0.8, metadata: Dict[str, Any] = None):
        """将新知识固化到向量存储，支持携带结构化元数据"""
        final_meta = {"topic": topic}
        if metadata:
            final_meta.update(metadata)
            
        item = MemoryItem(
            content=content,
            memory_type="semantic",
            importance=importance,
            metadata=final_meta
        )
        await self.storage.add([item])

    async def learn_document(self, text: str, doc_name: str, importance: float = 0.9):
        """
        [V4.6] 企业级文档索引接口
        利用标题感知分块算法，将长文档转化为具备上下文层级与溯源元数据的语义切片。
        """
        from app.core.memory.rag_utils import chunk_paragraphs, split_paragraphs_with_headings

        logger.info(f"📚 [SemanticMemory] 正在对文档进行结构化分块: {doc_name}")
        paragraphs = split_paragraphs_with_headings(text)
        chunks = chunk_paragraphs(paragraphs, chunk_tokens=500, overlap_tokens=50)
        items = [
            _build_semantic_chunk_item(idx, doc_name, chunk, importance)
            for idx, chunk in enumerate(chunks)
        ]
        await self.storage.add(items)
        logger.success(f"✅ [SemanticMemory] 文档索引完成 | {doc_name} | 切片数: {len(items)}")

    def format_for_prompt(self, items: List[MemoryItem]) -> str:
        """
        [V177.5] 将检索结果格式化为 LLM 提示词
        """
        if not items: return "未找到相关的物理表字段信息。"
        
        lines = ["【推荐的物理模型关联】"]
        idx = 1
        for item in items:
            # 兼容 MemoryItem.content 可能已经是 Dict 的情况 (从旧数据加载)
            data = item.content if isinstance(item.content, dict) else item.metadata
            col = data.get("column")
            tbl = data.get("table")
            if not col or not tbl or col == "unknown" or tbl == "unknown":
                continue
            desc = data.get("desc", "")
            lines.append(f"{idx}. [{tbl}.{col}] - {desc}")
            idx += 1
        
        if len(lines) == 1:
            return "未找到相关的物理表字段信息。"
        return "\n".join(lines)

    def get_avoidance_guides(self, query: str) -> str:
        """获取业务避坑指南"""
        if not hasattr(self, '_mapper'):
            self._mapper = MetadataMappingLayer()
        return self._mapper.detect(query)
