"""
app/core/memory/manager.py
==========================
[V177.4] 统一记忆管理中枢 (Memory Hub) - 旗舰版
"""

import os
import json
import re
from typing import Optional, List, Any, Dict
from loguru import logger
from datetime import datetime
import math
import numpy as np

from app.core.memory.base import MemoryItem
from app.core.memory.storage.vector import VectorStorage
from app.core.memory.storage.relational import RelationalStorage
from app.core.memory.storage.enterprise import DistributedVectorStorage, DistributedRelationalStorage
from app.core.memory.storage.graph import GraphStorage
from app.core.config import settings
from app.core.memory.types.semantic import SemanticMemory
from app.core.memory.types.episodic import EpisodicMemory
from app.core.memory.types.perceptual import PerceptualMemory
from app.core.memory.types.working import WorkingMemory
from app.infra.redis_client import redis_manager
from app.core.background_worker import bg_worker
from app.core.context import tenant_context
from app.core.memory.eviction_engine import eviction_engine, MemoryEvictionEngine
from app.core.memory.health_inspector import health_inspector, MemoryHealthInspector
from app.core.memory.pii_scrubber import pii_scrubber, PIIScrubber
from app.core.memory.hybrid_reranker import hybrid_reranker, HybridReranker
from app.core.memory.conflict_arbiter import memory_conflict_arbiter
from app.core.memory.admission_guard import validate_memory_admission
from app.core.memory.date_normalizer import normalize_relative_dates

_USER_SCOPED_CATEGORIES = frozenset({"feedback_rule", "user_preference"})
_HOT_TENANT_CATEGORIES = frozenset({"audit_convention", "explicit_request"})
USER_MEMORY_CHAR_LIMIT = 1375
AUDIT_MEMORY_CHAR_LIMIT = 2200
_MAX_PROMPT_SNAPSHOTS = 500
_CONSOLIDATION_CATEGORY_WEIGHTS: Dict[str, float] = {
    "explicit_request": 0.4,
    "user_preference": 0.35,
    "feedback_rule": 0.35,
    "audit_convention": 0.3,
    "risk_finding": 0.25,
    "sql_evidence": 0.25,
}


def render_prompt_memory_block(title: str, entries: List[str], char_limit: int) -> str:
    """将热层记忆条目渲染为有界容量感知的冻结快照文本块。"""
    cleaned = [str(e).strip() for e in entries if str(e).strip()]
    if not cleaned or char_limit <= 0:
        return ""

    sep = "\n§\n"
    selected: List[str] = []
    used_chars = 0
    for entry in cleaned:
        extra = len(entry) if not selected else len(sep) + len(entry)
        if used_chars + extra > char_limit:
            continue
        selected.append(entry)
        used_chars += extra

    if not selected:
        return ""

    pct = int(round((used_chars / char_limit) * 100))
    header = (
        f"{'=' * 40}\n"
        f"{title} [{pct}% - {used_chars:,}/{char_limit:,} chars]\n"
        f"{'=' * 40}"
    )
    return f"{header}\n{sep.join(selected)}"


class MemoryHub:
    """
    工业级记忆中枢：实现多级记忆的分发、检索与持久化。
    """
    _instance = None

    def __new__(cls):
        if cls._instance is None:
            cls._instance = super(MemoryHub, cls).__new__(cls)
            cls._instance._init_hub()
        return cls._instance

    def _init_hub(self):
        # [V185.0] 存储工厂：根据配置切换本地/分布式模式
        # 优先读取 pydantic 字段，兼容旧版 getattr 逻辑
        mode = getattr(settings, "memory_mode", "LOCAL").upper()
        
        if mode == "ENTERPRISE":
            logger.warning("🚀 [MemoryHub] 检测到企业模式：正在建立分布式集群连接池...")
            milvus_uri = getattr(settings, "milvus_uri", getattr(settings, "MILVUS_URI", "milvus://localhost:19530"))
            postgres_uri = getattr(settings, "postgres_uri", getattr(settings, "POSTGRES_URI", "postgresql://user@localhost/argus"))
            self.vector_storage = DistributedVectorStorage(cluster_uri=milvus_uri)
            self.relational_storage = DistributedRelationalStorage(pool_uri=postgres_uri)
        else:
            logger.info("🏠 [MemoryHub] 运行于本地开发模式：使用 SQLite/FAISS 后端")
            self.vector_storage = VectorStorage(storage_dir="data/memory_v3")
            self.relational_storage = RelationalStorage(db_path="data/memory_v3/episodic.db")
            
        # [V4.5] 物理隔离连接池
        self.storage_pool: Dict[str, Dict[str, Any]] = {}
        
        # [V4.0] 感知记忆独立存储
        self.perceptual_vector_storage = VectorStorage(storage_dir="data/memory_v4/perceptual")
        self.graph_storage = GraphStorage()
        
        # 2. 初始化逻辑层 (Types)
        self.semantic = SemanticMemory(storage=self.vector_storage)
        self.episodic = EpisodicMemory(storage=self.relational_storage)
        self.perceptual = PerceptualMemory(storage=self.perceptual_vector_storage)
        self.working = WorkingMemory(redis_client=redis_manager)
        self.working_cache = self.working.cache  # 内存 L0 缓存共享同一字典引用
        self.eviction_engine = eviction_engine
        self.health_inspector = health_inspector
        self._gc_timer = None
        self._gc_running = False
        self._prompt_snapshot_cache: Dict[tuple, str] = {}
        
        logger.info(f"🧠 [MemoryHub] 工业级记忆中枢已加固 (V4.6.0) | 二阶段检索 | PII脱敏 | L0-L1分布式工作记忆")

    def attach_component(self, name: str, component: Any):
        """兼容性占位：支持旧版模块挂载逻辑"""
        logger.debug(f"🔗 [MemoryHub] 接收到旧版组件挂载请求 ({name})，已自动忽略。")
        pass

    @staticmethod
    def _filter_by_scope(items: List[MemoryItem], user_id: Optional[str] = None) -> List[MemoryItem]:
        """Filter out user-scoped memories belonging to other users."""
        filtered: List[MemoryItem] = []
        for item in items:
            meta = item.metadata or {}
            scope = str(meta.get("scope") or "").strip().lower()
            if scope == "user":
                owner = meta.get("user_id")
                if not user_id or owner != user_id:
                    continue
            filtered.append(item)
        return filtered

    async def query(self, text: str, limit: int = 12, user_id: Optional[str] = None) -> List[MemoryItem]:
        """
        [V4.6] 全域混合检索 (Industrial Rank Fusion)
        集成语义、情景、感知及工作记忆，并执行二阶段物理重排。
        """
        t_id = tenant_context.get() or "default"
        logger.debug(f"🔍 [MemoryHub] 收到全局检索请求 | Tenant: {t_id} | Query: {text[:30]}")
        
        # 1. 执行全量召回
        results = await self.recall(text, limit=limit, tenant_id=t_id, user_id=user_id)
        
        # 2. 补全工作记忆 (L0)
        working_hits = self._filter_by_scope(
            self.search_working(text, limit=3, tenant_id=t_id),
            user_id=user_id,
        )
        
        # 3. 最终融合与去重
        final_list = self._rerank_results(text, results + working_hits, limit)
        return final_list

    async def recall(
        self,
        query: str,
        limit: int = 5,
        tenant_id: str = "default",
        user_id: Optional[str] = None,
    ) -> List[MemoryItem]:
        """
        [V4.6] 企业级两阶段召回 (Two-Stage Retrieval)
        并发检索语义、感知与情景记忆，并按租户物理分片路由与 Scope 隔离过滤。
        """
        # 1. 物理初筛 (3倍超量召回)
        top_k = limit * 3
        
        # 获取当前租户的存储句柄
        storage = self._get_tenant_storage(tenant_id)
        
        # 执行并发召回 (语义 + 感知 + 情景)
        recall_tasks = [
            self.semantic.recall(query, limit=top_k, tenant_id=tenant_id, storage=storage["vector"]),
            self.perceptual.recall(query, limit=top_k, tenant_id=tenant_id),
            self.episodic.recall_experience(query, limit=top_k, tenant_id=tenant_id, storage=storage["relational"]),
        ]
        
        import asyncio
        results = await asyncio.gather(*recall_tasks)
        all_candidates = self._filter_by_scope(
            [item for sublist in results for item in sublist],
            user_id=user_id,
        )
        
        # 2. 物理精排
        return self._rerank_results(query, all_candidates, limit)

    def _rerank_results(self, query: str, candidates: List[MemoryItem], limit: int) -> List[MemoryItem]:
        """[V4.6 Deep Module] 工业级启发式重排器 (Heuristic Reranker)"""
        return hybrid_reranker.rerank(query=query, candidates=candidates, limit=limit)

    def _calculate_hybrid_score(self, item: MemoryItem) -> float:
        """[V4.0 Deep Module] 核心评分函数：融合相似度、重要性与时间衰减"""
        return hybrid_reranker.calculate_hybrid_score(item)

    def store_working(self, key: str, value: Any, ttl: int = 3600, tenant_id: Optional[str] = None):
        """[V4.6 Deep Module] 工业级二级工作记忆存储"""
        t_id = tenant_id or tenant_context.get() or "default"
        self.working.store(key, value, ttl=ttl, tenant_id=t_id)

    def recall_working(self, key: str, tenant_id: Optional[str] = None) -> Optional[Any]:
        """[V4.6 Deep Module] 分布式工作记忆召回"""
        t_id = tenant_id or tenant_context.get() or "default"
        return self.working.recall(key, tenant_id=t_id)

    def search_working(self, query: str, limit: int = 5, tenant_id: Optional[str] = None) -> List[MemoryItem]:
        """[V4.0 Deep Module] 工作记忆混合检索：基于词法匹配的高性能召回"""
        t_id = tenant_id or tenant_context.get() or "default"
        return self.working.search(query, limit=limit, tenant_id=t_id)

    async def consolidate(self, key: str, importance_threshold: float = 0.7):
        """
        [V178.7] 记忆巩固：将有价值的工作记忆转化为长期记忆
        结合执行成功信号、显式分类（category）与来源权重（source）打分，
        并完整保留 scope / user_id / category / source 元数据。
        """
        val = self.recall_working(key)
        if not val:
            return

        importance = 0.5
        meta: Optional[Dict[str, Any]] = None
        category_norm = ""

        if isinstance(val, dict):
            meta = dict(val)
            category_norm = str(meta.get("category") or "").strip().lower()
            source_norm = str(meta.get("source") or "").strip().lower()

            if meta.get("success") is True:
                importance += 0.3
            if "SQL" in str(val):
                importance += 0.2
            importance += _CONSOLIDATION_CATEGORY_WEIGHTS.get(category_norm, 0.0)
            if source_norm == "user_explicit":
                importance += 0.2
            if category_norm == "explicit_request" and not source_norm:
                meta["source"] = "user_explicit"
            if "scope" not in meta:
                is_user_scoped = category_norm in _USER_SCOPED_CATEGORIES and bool(meta.get("user_id"))
                meta["scope"] = "user" if is_user_scoped else "tenant"

        importance = min(1.0, importance)

        if importance >= importance_threshold:
            target_type = "episodic" if "question" in str(val) else "semantic"
            allowed, reason = validate_memory_admission(val, target_type, meta)
            if not allowed:
                logger.warning(f"🚫 [MemoryHub] 记忆巩固被准入门禁拦截 ({key}): {reason}")
                return
            logger.info(f"✨ [MemoryHub] 发现高价值信息 ({key})，正在进行记忆巩固...")
            if target_type == "episodic":
                await self.episodic.record_episode(str(key), val, importance)
            else:
                await self.semantic.learn(
                    str(val),
                    topic=category_norm or "consolidated",
                    importance=importance,
                    metadata=meta,
                )

    def _get_tenant_storage(self, tenant_id: str) -> Dict[str, Any]:
        """
        [V4.6] 企业级存储路由网关
        1. ENTERPRISE 模式：直接返回具备分片能力的全局集群句柄
        2. LOCAL 模式：执行物理目录分片与句柄缓存
        """
        mode = getattr(settings, "memory_mode", "LOCAL").upper()
        
        # 路径 A: 集群模式 (分布式存储本身具备逻辑隔离能力)
        if mode == "ENTERPRISE":
            return {
                "vector": self.vector_storage,
                "relational": self.relational_storage
            }
            
        # 路径 B: 本地物理分片模式
        if tenant_id not in self.storage_pool:
            base_path = f"data/memory_v4/tenants/{tenant_id}"
            
            try:
                # 物理环境预检：确保父目录存在且具备写入权限
                os.makedirs(base_path, exist_ok=True)
                
                logger.info(f"📁 [MemoryHub] 正在为租户 {tenant_id} 初始化物理存储分片...")
                self.storage_pool[tenant_id] = {
                    "vector": VectorStorage(storage_dir=f"{base_path}/vector"),
                    "relational": RelationalStorage(db_path=f"{base_path}/episodic.db")
                }
            except Exception as e:
                logger.error(f"❌ [MemoryHub] 租户物理分片初始化失败: {e}")
                # 紧急降级：返回默认存储句柄防止流程中断
                return {
                    "vector": self.vector_storage,
                    "relational": self.relational_storage
                }
                
        return self.storage_pool[tenant_id]

    async def add_memory(self, content: str, memory_type: str = "working", importance: float = 0.5, **metadata) -> str:
        """[V4.5] 工业级记忆入库：支持异步流水线与物理脱敏"""
        t_id = tenant_context.get() or metadata.get("tenant_id", "default")
        metadata["tenant_id"] = t_id
        
        # 1. 物理脱敏 (PII Scrubbing) 与相对日期绝对化
        safe_content = normalize_relative_dates(self._mask_sensitive_data(str(content)))

        # 1.5 Scope 隔离（user 个人偏好/纠正 vs tenant/global 审计规范）
        category_norm = str(metadata.get("category") or "").strip().lower()
        if "scope" not in metadata:
            is_user_scoped = category_norm in _USER_SCOPED_CATEGORIES and bool(metadata.get("user_id"))
            metadata["scope"] = "user" if is_user_scoped else "tenant"

        # 1.6 来源置信度兜底（明确请求默认为 user_explicit，与 conflict_arbiter 对齐）
        if category_norm == "explicit_request" and not metadata.get("source"):
            metadata["source"] = "user_explicit"
        
        # 2. 工作记忆同步处理
        if memory_type == "working":
            key = metadata.get("key", f"msg_{datetime.now().strftime('%Y%m%d_%H%M%S')}")
            self.store_working(key, safe_content, tenant_id=t_id)
            return f"✅ [Working] 已存入 L0 缓存 (Key: {key})"

        # 2.5 长期记忆准入门禁（拦截临时任务状态、代码路径、配置、Git/调试噪声、不可见 Unicode）
        allowed, reason = validate_memory_admission(safe_content, memory_type, metadata)
        if not allowed:
            logger.warning(f"🚫 [AdmissionGuard] 拒绝写入长期记忆 ({memory_type}): {reason}")
            return f"🚫 [AdmissionGuard] 拒绝写入长期记忆 ({memory_type}): {reason}"

        # 2.6 热层精确去重与有界容量检查（80% 预警、超限返回 current_entries）
        capacity_note = ""
        is_hot_semantic = memory_type == "semantic" and (
            metadata.get("scope") == "user" or category_norm in _HOT_TENANT_CATEGORIES
        )
        if is_hot_semantic:
            hot_check = self.check_hot_memory_write(
                content=safe_content,
                scope=str(metadata.get("scope") or "tenant"),
                user_id=metadata.get("user_id"),
                tenant_id=t_id,
            )
            if hot_check.get("duplicate"):
                return f"ℹ️ [MemoryHub] 未添加重复项 [{hot_check.get('usage')}]"
            if not hot_check.get("ok"):
                entries_preview = json.dumps(hot_check.get("current_entries", []), ensure_ascii=False)
                return (
                    f"⚠️ [CAPACITY_EXCEEDED] 热层记忆已达上限 [{hot_check.get('usage')}]，"
                    f"请先使用 replace/remove 合并或精简后再添加。current_entries={entries_preview}"
                )
            if hot_check.get("warning") == "NEAR_CAPACITY":
                capacity_note = f" ⚠️ 容量已达 [{hot_check.get('usage')}]，建议先合并旧条目"
            
        # 3. 长期记忆异步处理 (非阻塞主审计流程)
        bg_worker.submit(
            self._background_ingestion_pipeline,
            safe_content, memory_type, importance, metadata, t_id
        )
        
        return f"🚀 [MemoryHub] 记忆已提交至异步入库流水线 (Tenant: {t_id}){capacity_note}"

    def _background_ingestion_pipeline(self, content: str, m_type: str, importance: float, metadata: Dict, t_id: str):
        """[物理硬化] 后台入库流水线：处理实体提取与分布式锁"""
        lock_key = f"memory:write:{t_id}"
        
        # 使用分布式锁确保物理文件写入不冲突
        with redis_manager.dist_lock(lock_key, timeout=20) as acquired:
            if not acquired:
                logger.warning(f"⚠️ [MemoryHub] 获取租户 {t_id} 写入锁失败，任务将重新入队。")
                return
                
            try:
                storage = self._get_tenant_storage(t_id)
                
                # 物理实体提取 (调用 LLM/NLP)
                from app.core.memory.entity_extractor import extract_graph
                graph_data = extract_graph([content])
                extracted_entities = []
                for node in graph_data.get("nodes", []):
                    cat_map = {0: "Hospital", 1: "Patient", 2: "Policy", 3: "Record", 4: "Amount"}
                    extracted_entities.append({
                        "label": cat_map.get(node.get("category"), "GenericEntity"),
                        "name": node.get("name")
                    })
                metadata["extracted_entities"] = extracted_entities
                
                # 物理持久化
                item = MemoryItem(content=content, importance=importance, metadata=metadata, timestamp=datetime.now())
                
                # 运行异步存储逻辑
                import asyncio
                loop = asyncio.new_event_loop()
                asyncio.set_event_loop(loop)
                try:
                    if m_type == "semantic":
                        if hasattr(storage["vector"], "upsert_with_conflict_resolution"):
                            loop.run_until_complete(
                                storage["vector"].upsert_with_conflict_resolution(item, arbiter=memory_conflict_arbiter)
                            )
                        else:
                            loop.run_until_complete(storage["vector"].add([item]))
                        if hasattr(self, "graph_storage") and self.graph_storage is not None:
                            loop.run_until_complete(self.graph_storage.add([item]))
                    elif m_type == "episodic":
                        loop.run_until_complete(storage["relational"].add([item]))
                    elif m_type == "perceptual":
                        loop.run_until_complete(self.perceptual.add_image(metadata.get("file_path", ""), content, importance, **metadata))
                finally:
                    loop.close()
                logger.info(f"✨ [MemoryHub] 异步入库完成 | Type: {m_type} | Tenant: {t_id}")
            except Exception as e:
                logger.error(f"❌ [MemoryHub] 异步入库失败: {e}")

    def _mask_sensitive_data(self, text: str) -> str:
        """[V4.6 Deep Module] 企业级物理脱敏引擎 (PII Scrubber)"""
        return pii_scrubber.mask_sensitive_data(text)

    async def forget_memories(
        self,
        strategy: str = "combined",
        threshold: float = 0.2,
        max_age_days: int = 30
    ) -> Dict[str, int]:
        """
        [V4.6 Deep Module] 工业级三维淘汰引擎
        委托至 MemoryEvictionEngine 深模块执行参数校验与三维协同清理。
        """
        return await self.eviction_engine.evict(
            relational_storage=self.relational_storage,
            vector_storage=self.vector_storage,
            working_cache=self.working_cache,
            strategy=strategy,
            threshold=threshold,
            max_age_days=max_age_days,
        )

    def start_periodic_gc(
        self,
        interval_seconds: int = 3600,
        strategy: str = "combined",
        threshold: float = 0.2,
        max_age_days: int = 30,
    ) -> None:
        """启动后台周期性三维记忆 GC 调度（守护线程定时器）"""
        import threading
        self.stop_periodic_gc()
        self._gc_running = True

        def _run_and_reschedule():
            if not self._gc_running:
                return
            import asyncio
            loop = asyncio.new_event_loop()
            try:
                loop.run_until_complete(
                    self.forget_memories(strategy=strategy, threshold=threshold, max_age_days=max_age_days)
                )
            except Exception as e:
                logger.error(f"❌ [MemoryHub] 定时 GC 执行异常: {e}")
            finally:
                loop.close()

            if self._gc_running:
                self._gc_timer = threading.Timer(interval_seconds, _run_and_reschedule)
                self._gc_timer.daemon = True
                self._gc_timer.start()

        self._gc_timer = threading.Timer(interval_seconds, _run_and_reschedule)
        self._gc_timer.daemon = True
        self._gc_timer.start()
        logger.info(f"🕒 [MemoryHub] 已启动后台周期性记忆 GC | 间隔: {interval_seconds}s")

    def stop_periodic_gc(self) -> None:
        """停止后台周期性记忆 GC 调度"""
        self._gc_running = False
        if self._gc_timer is not None:
            self._gc_timer.cancel()
            self._gc_timer = None

    def get_stats(self) -> Dict[str, Any]:
        """
        [V4.6 Deep Module] 企业级健康信标
        委托至 MemoryHealthInspector 深模块聚合多层度量指标。
        """
        return self.health_inspector.inspect(
            working_cache=self.working_cache,
            perceptual_component=self.perceptual,
            storage_pool=self.storage_pool,
            memory_mode=getattr(settings, "memory_mode", "LOCAL"),
            redis_client=redis_manager,
            vector_storage=self.vector_storage,
            relational_storage=self.relational_storage,
        )

    def list_user_preferences(
        self,
        user_id: str,
        tenant_id: Optional[str] = None,
        limit: int = 50,
    ) -> List[Dict[str, Any]]:
        """只读列出指定用户在当前租户下的 scope='user' 偏好与纠正记录。"""
        clean_user_id = str(user_id or "").strip()
        if not clean_user_id or limit <= 0:
            return []

        t_id = tenant_id or tenant_context.get() or "default"
        storage = self._get_tenant_storage(t_id)
        vector_store = storage.get("vector")
        raw_items = getattr(vector_store, "items", None)
        if not raw_items:
            return []

        matched = []
        for item in raw_items:
            meta = item.metadata or {}
            if (
                str(meta.get("scope") or "").strip().lower() == "user"
                and meta.get("user_id") == clean_user_id
                and meta.get("tenant_id", "default") == t_id
            ):
                matched.append(item)

        matched.sort(key=lambda x: x.timestamp, reverse=True)
        return [
            {
                "content": str(item.content),
                "category": meta.get("category") or "",
                "source": meta.get("source") or "",
                "importance": item.importance,
                "timestamp": item.timestamp.isoformat() if hasattr(item.timestamp, "isoformat") else str(item.timestamp),
            }
            for item in matched[:limit]
            for meta in (item.metadata or {},)
        ]

    def delete_user_preference(
        self,
        user_id: str,
        content: str,
        tenant_id: Optional[str] = None,
    ) -> int:
        """删除指定用户在当前租户下匹配内容的 scope='user' 偏好记忆，返回删除条数。"""
        clean_user_id = str(user_id or "").strip()
        clean_content = str(content or "").strip()
        if not clean_user_id or not clean_content:
            return 0

        t_id = tenant_id or tenant_context.get() or "default"
        storage = self._get_tenant_storage(t_id)
        vector_store = storage.get("vector")
        raw_items = getattr(vector_store, "items", None)
        if not raw_items:
            return 0

        kept = []
        removed = 0
        for item in raw_items:
            meta = item.metadata or {}
            is_target = (
                str(meta.get("scope") or "").strip().lower() == "user"
                and meta.get("user_id") == clean_user_id
                and meta.get("tenant_id", "default") == t_id
                and str(item.content).strip() == clean_content
            )
            if is_target:
                removed += 1
            else:
                kept.append(item)

        if removed > 0:
            vector_store.items = kept
            if hasattr(vector_store, "_rebuild_index"):
                vector_store._rebuild_index()
            if hasattr(vector_store, "_save"):
                vector_store._save()
        return removed

    def _collect_hot_entries(
        self,
        vector_store: Any,
        tenant_id: str,
        user_id: Optional[str],
        scope: str,
    ) -> List[Any]:
        """筛选热层记忆条目：user 级或 tenant 级核心约定/明确请求。"""
        raw_items = getattr(vector_store, "items", None)
        if not raw_items:
            return []

        scope_norm = str(scope or "user").strip().lower()
        clean_user_id = str(user_id or "").strip()
        if scope_norm == "user" and not clean_user_id:
            return []

        matched = []
        for item in raw_items:
            meta = item.metadata or {}
            if meta.get("tenant_id", "default") != tenant_id:
                continue
            item_scope = str(meta.get("scope") or "").strip().lower()
            if scope_norm == "user":
                if item_scope == "user" and meta.get("user_id") == clean_user_id:
                    matched.append(item)
            else:
                category_norm = str(meta.get("category") or "").strip().lower()
                if item_scope in ("", "tenant") and category_norm in _HOT_TENANT_CATEGORIES:
                    matched.append(item)
        return matched

    @staticmethod
    def _entries_char_usage(items: List[Any]) -> int:
        texts = [str(it.content).strip() for it in items if str(it.content).strip()]
        if not texts:
            return 0
        return sum(len(t) for t in texts) + (len(texts) - 1) * len("\n§\n")

    def check_hot_memory_write(
        self,
        content: str,
        scope: str = "user",
        user_id: Optional[str] = None,
        tenant_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        """热层写入前置检查：精确去重、超限返回 current_entries、>=80% 预警。"""
        clean_content = str(content or "").strip()
        scope_norm = str(scope or "user").strip().lower()
        t_id = tenant_id or tenant_context.get() or "default"
        char_limit = USER_MEMORY_CHAR_LIMIT if scope_norm == "user" else AUDIT_MEMORY_CHAR_LIMIT

        try:
            storage = self._get_tenant_storage(t_id)
            vector_store = storage.get("vector")
        except Exception:
            return {"ok": True, "usage": f"0% - 0/{char_limit:,} chars"}

        existing = self._collect_hot_entries(vector_store, t_id, user_id, scope=scope_norm)
        used_chars = self._entries_char_usage(existing)
        used_pct = int(round((used_chars / char_limit) * 100)) if char_limit > 0 else 0
        usage_str = f"{used_pct}% - {used_chars:,}/{char_limit:,} chars"

        if any(str(it.content).strip() == clean_content for it in existing):
            return {"ok": True, "duplicate": True, "usage": usage_str}

        extra = len(clean_content) if not existing else len("\n§\n") + len(clean_content)
        projected = used_chars + extra
        if projected > char_limit:
            return {
                "ok": False,
                "error": "CAPACITY_EXCEEDED",
                "usage": usage_str,
                "current_entries": [str(it.content).strip() for it in existing],
            }

        projected_pct = int(round((projected / char_limit) * 100)) if char_limit > 0 else 0
        result: Dict[str, Any] = {
            "ok": True,
            "usage": f"{projected_pct}% - {projected:,}/{char_limit:,} chars",
        }
        if projected_pct >= 80:
            result["warning"] = "NEAR_CAPACITY"
        return result

    def get_frozen_prompt_memory(
        self,
        session_id: str,
        user_id: Optional[str] = None,
        tenant_id: Optional[str] = None,
    ) -> str:
        """
        返回会话级冻结的记忆快照（同一 session_id 内不变，以保住 LLM Prefix Cache）。
        """
        cache = getattr(self, "_prompt_snapshot_cache", None)
        if cache is None:
            cache = {}
            self._prompt_snapshot_cache = cache

        t_id = tenant_id or tenant_context.get() or "default"
        clean_user_id = str(user_id or "").strip()
        cache_key = (t_id, clean_user_id, str(session_id or ""))
        if cache_key in cache:
            return cache[cache_key]

        storage = self._get_tenant_storage(t_id)
        vector_store = storage.get("vector")
        blocks: List[str] = []

        audit_items = self._collect_hot_entries(vector_store, t_id, clean_user_id, scope="tenant")
        audit_block = render_prompt_memory_block(
            "AUDIT MEMORY",
            [str(it.content) for it in audit_items],
            AUDIT_MEMORY_CHAR_LIMIT,
        )
        if audit_block:
            blocks.append(audit_block)

        if clean_user_id:
            user_items = self._collect_hot_entries(vector_store, t_id, clean_user_id, scope="user")
            user_block = render_prompt_memory_block(
                "USER PROFILE",
                [str(it.content) for it in user_items],
                USER_MEMORY_CHAR_LIMIT,
            )
            if user_block:
                blocks.append(user_block)

        snapshot = "\n\n".join(blocks)
        if len(cache) >= _MAX_PROMPT_SNAPSHOTS:
            oldest_key = next(iter(cache))
            cache.pop(oldest_key, None)
        cache[cache_key] = snapshot
        return snapshot

    def get_layered_prompt_memory(
        self,
        session_id: str,
        turn_index: int = 1,
        user_id: Optional[str] = None,
        tenant_id: Optional[str] = None,
        supplement_provider: Optional[Any] = None,
        config: Optional[Any] = None,
    ) -> str:
        """
        返回按双层刷新节奏组装的记忆快照（复用冻结基础层 + 可选限长会话补充层）。
        """
        from app.core.memory.layered_context import LayeredContextAssembler, LayeredContextConfig

        assembler = getattr(self, "_layered_context_assembler", None)
        if config is not None or assembler is None:
            resolved_cfg = config if isinstance(config, LayeredContextConfig) else LayeredContextConfig()
            assembler = LayeredContextAssembler(resolved_cfg)
            if config is None:
                self._layered_context_assembler = assembler

        def _base_provider(is_warm: bool) -> str:
            if is_warm:
                self.invalidate_prompt_snapshot(
                    session_id,
                    user_id=user_id,
                    tenant_id=tenant_id,
                    clear_layered=False,
                )
            return self.get_frozen_prompt_memory(session_id, user_id=user_id, tenant_id=tenant_id)

        merged, _ = assembler.assemble(
            session_id=session_id,
            turn_index=turn_index,
            base_provider=_base_provider,
            supplement_provider=supplement_provider,
        )
        return merged

    def invalidate_prompt_snapshot(
        self,
        session_id: str,
        user_id: Optional[str] = None,
        tenant_id: Optional[str] = None,
        clear_layered: bool = True,
    ) -> bool:
        """显式清除指定会话的冻结快照（仅用于测试或手动刷新）。"""
        if clear_layered:
            assembler = getattr(self, "_layered_context_assembler", None)
            if assembler is not None:
                assembler.invalidate(session_id)
        cache = getattr(self, "_prompt_snapshot_cache", None)
        if not cache:
            return False
        t_id = tenant_id or tenant_context.get() or "default"
        cache_key = (t_id, str(user_id or "").strip(), str(session_id or ""))
        return cache.pop(cache_key, None) is not None

    def replace_memory_by_substring(
        self,
        old_text: str,
        new_content: str,
        user_id: Optional[str] = None,
        tenant_id: Optional[str] = None,
        scope: str = "user",
    ) -> Dict[str, Any]:
        """按唯一子串替换热层记忆条目（匹配 0 条或多条均拒绝），保留准入门禁与脱敏。"""
        needle = str(old_text or "").strip()
        if not needle:
            return {"ok": False, "error": "EMPTY_OLD_TEXT"}

        scope_norm = str(scope or "user").strip().lower()
        t_id = tenant_id or tenant_context.get() or "default"
        clean_user_id = str(user_id or "").strip()
        if scope_norm == "user" and not clean_user_id:
            return {"ok": False, "error": "MISSING_USER_ID"}

        safe_content = normalize_relative_dates(self._mask_sensitive_data(str(new_content or "").strip()))
        allowed, reason = validate_memory_admission(safe_content, "semantic", {"scope": scope_norm})
        if not allowed:
            return {"ok": False, "error": f"ADMISSION_REJECTED:{reason}"}

        storage = self._get_tenant_storage(t_id)
        vector_store = storage.get("vector")
        candidates = self._collect_hot_entries(vector_store, t_id, clean_user_id, scope=scope_norm)
        matches = [it for it in candidates if needle in str(it.content)]

        if len(matches) == 0:
            return {"ok": False, "error": "NOT_FOUND"}
        if len(matches) > 1:
            return {"ok": False, "error": "AMBIGUOUS_MATCH", "match_count": len(matches)}

        target = matches[0]
        target.content = safe_content
        target.timestamp = datetime.now()
        if hasattr(vector_store, "_rebuild_index"):
            vector_store._rebuild_index()
        if hasattr(vector_store, "_save"):
            vector_store._save()

        char_limit = USER_MEMORY_CHAR_LIMIT if scope_norm == "user" else AUDIT_MEMORY_CHAR_LIMIT
        used_chars = self._entries_char_usage(candidates)
        pct = int(round((used_chars / char_limit) * 100))
        result: Dict[str, Any] = {
            "ok": True,
            "replaced": 1,
            "usage": f"{pct}% - {used_chars:,}/{char_limit:,} chars",
        }
        if used_chars > char_limit:
            result["warning"] = "CAPACITY_EXCEEDED"
        return result

    def remove_memory_by_substring(
        self,
        old_text: str,
        user_id: Optional[str] = None,
        tenant_id: Optional[str] = None,
        scope: str = "user",
    ) -> Dict[str, Any]:
        """按唯一子串删除热层记忆条目（匹配 0 条或多条均拒绝）。"""
        needle = str(old_text or "").strip()
        if not needle:
            return {"ok": False, "error": "EMPTY_OLD_TEXT"}

        scope_norm = str(scope or "user").strip().lower()
        t_id = tenant_id or tenant_context.get() or "default"
        clean_user_id = str(user_id or "").strip()
        if scope_norm == "user" and not clean_user_id:
            return {"ok": False, "error": "MISSING_USER_ID"}

        storage = self._get_tenant_storage(t_id)
        vector_store = storage.get("vector")
        candidates = self._collect_hot_entries(vector_store, t_id, clean_user_id, scope=scope_norm)
        matches = [it for it in candidates if needle in str(it.content)]

        if len(matches) == 0:
            return {"ok": False, "error": "NOT_FOUND"}
        if len(matches) > 1:
            return {"ok": False, "error": "AMBIGUOUS_MATCH", "match_count": len(matches)}

        target = matches[0]
        vector_store.items = [it for it in vector_store.items if it is not target]
        if hasattr(vector_store, "_rebuild_index"):
            vector_store._rebuild_index()
        if hasattr(vector_store, "_save"):
            vector_store._save()

        remaining = [it for it in candidates if it is not target]
        char_limit = USER_MEMORY_CHAR_LIMIT if scope_norm == "user" else AUDIT_MEMORY_CHAR_LIMIT
        used_chars = self._entries_char_usage(remaining)
        pct = int(round((used_chars / char_limit) * 100))
        return {
            "ok": True,
            "removed": 1,
            "usage": f"{pct}% - {used_chars:,}/{char_limit:,} chars",
        }

    def get_summary(self) -> str:
        """[V4.6 Deep Module] 获取记忆库人类可读摘要 (供 Agent Prompt 注入)"""
        stats = self.get_stats()
        return self.health_inspector.format_summary(stats)

# 全局单例
memory_hub = MemoryHub()
