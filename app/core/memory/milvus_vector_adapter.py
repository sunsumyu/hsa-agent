"""
app/core/memory/milvus_vector_adapter.py
===================================
[Matt Pocock Deep Module] Milvus 向量存储与检索适配器 (dense + sparse 混合)

核心职责：
1. 封装 MilvusClient 连接与单例管理，支持 URI / 用户名密码 / Token 鉴权。
2. Collection 规范化复用 Qdrant 适配器的路径转名逻辑（argus_ 前缀 + 路径净化）。
3. 双向量 Schema：dense_vector (HNSW/COSINE) + sparse_vector (SPARSE_INVERTED_INDEX/IP)，
   sparse 侧由本地哈希 BM25 编码器 (sparse_embedding) 生成，零模型下载、跨进程确定性。
4. 服务端融合策略可切换 (MILVUS_FUSION_MODE)：
   - rrf (默认): AnnSearchRequest + RRFRanker 倒数秩融合，与分数尺度无关
   - weighted: WeightedRanker 归一化分数加权求和 (MILVUS_WEIGHT_DENSE/SPARSE)
   老版本 Milvus 或异常时自动降级 dense-only search。
5. 应用层 Cross-Encoder 精排级 (MILVUS_RERANK=cross_encoder 开启)：融合超采 k×3 候选，
   调 RERANK_API_URL 精排 API 重排后截回 k；未配置/超时自动保持融合顺序。
6. 异常安全保障：网络或服务端异常时安全记录错误并返回优雅降级状态。
"""

from __future__ import annotations

import hashlib
import os
from typing import Any, Dict, List, Optional, Tuple
from loguru import logger
from langchain_core.documents import Document

from app.core.memory.qdrant_vector_adapter import path_to_collection_name
from app.core.memory.sparse_embedding import sparse_embedding_engine

try:
    from pymilvus import MilvusClient, DataType, AnnSearchRequest, RRFRanker, WeightedRanker
    MILVUS_AVAILABLE = True
except ImportError:
    MILVUS_AVAILABLE = False
    MilvusClient = None
    DataType = None
    AnnSearchRequest = None
    RRFRanker = None
    WeightedRanker = None

DEFAULT_MILVUS_URI = "http://localhost:19530"


def stable_doc_id(storage_path: str, page_content: str) -> str:
    """确定性文档主键：内容 md5 前 32 位，保证重复写入幂等 upsert 而非追加重复"""
    digest = hashlib.md5(f"{storage_path}::{page_content}".encode("utf-8")).hexdigest()
    return digest[:32]


def _env_int(key: str, default: int) -> int:
    try:
        return int(os.getenv(key, str(default)))
    except (TypeError, ValueError):
        return default


def _env_float(key: str, default: float) -> float:
    try:
        return float(os.getenv(key, str(default)))
    except (TypeError, ValueError):
        return default


class MilvusVectorAdapter:
    """Milvus 向量存储适配器 (dense + sparse 混合检索)"""

    def __init__(
        self,
        uri: Optional[str] = None,
        user: Optional[str] = None,
        password: Optional[str] = None,
        token: Optional[str] = None,
        timeout: int = 15,
        hnsw_m: int = 32,
        hnsw_ef_construct: int = 256,
        rrf_k: int = 0,
        fusion_mode: str = "",
        weight_dense: float = 0.0,
        weight_sparse: float = 0.0,
        rerank_mode: str = "",
    ):
        self.uri = uri or os.getenv("MILVUS_URI", DEFAULT_MILVUS_URI)
        self.user = user or os.getenv("MILVUS_USER")
        self.password = password or os.getenv("MILVUS_PASSWORD")
        self.token = token or os.getenv("MILVUS_TOKEN")
        self.timeout = timeout
        self.hnsw_m = hnsw_m
        self.hnsw_ef_construct = hnsw_ef_construct
        # 融合策略: rrf (倒数秩融合, 默认) | weighted (归一化分数加权求和)
        self.fusion_mode = (
            fusion_mode or os.getenv("MILVUS_FUSION_MODE", "rrf")
        ).lower().strip()
        self.rrf_k = rrf_k or _env_int("MILVUS_RRF_K", 60)
        self.weight_dense = weight_dense or _env_float("MILVUS_WEIGHT_DENSE", 0.7)
        self.weight_sparse = weight_sparse or _env_float("MILVUS_WEIGHT_SPARSE", 0.3)
        # 应用层 Cross-Encoder 精排级: off (默认) | cross_encoder
        self.rerank_mode = (
            rerank_mode or os.getenv("MILVUS_RERANK", "off")
        ).lower().strip()
        self._client: Optional[Any] = None

    def _build_ranker(self) -> Any:
        """按 MILVUS_FUSION_MODE 构建服务端融合 ranker（RRF 或归一化加权求和）"""
        if self.fusion_mode == "weighted" and WeightedRanker is not None:
            return WeightedRanker(self.weight_dense, self.weight_sparse)
        if self.fusion_mode == "weighted" and WeightedRanker is None:
            logger.warning("[MilvusVectorAdapter] 当前 pymilvus 不含 WeightedRanker，回退 RRF 融合")
        return RRFRanker(k=self.rrf_k)

    def _get_client(self) -> Optional[Any]:
        if not MILVUS_AVAILABLE:
            logger.warning("[MilvusVectorAdapter] pymilvus 未安装 (pip install pymilvus)")
            return None
        uri = self.uri or os.getenv("MILVUS_URI", DEFAULT_MILVUS_URI)
        if self._client is None:
            try:
                kwargs: Dict[str, Any] = {"uri": uri, "timeout": self.timeout}
                if self.user and self.password:
                    kwargs["user"] = self.user
                    kwargs["password"] = self.password
                if self.token:
                    kwargs["token"] = self.token
                self._client = MilvusClient(**kwargs)
            except Exception as e:
                logger.error(f"[MilvusVectorAdapter] 初始化连接失败 ({uri}): {e}")
                return None
        return self._client

    # ------------------------------------------------------------------
    # Collection 管理
    # ------------------------------------------------------------------
    def has_index(self, storage_path: str) -> bool:
        client = self._get_client()
        if not client:
            return False
        col_name = path_to_collection_name(storage_path)
        try:
            return bool(client.has_collection(col_name))
        except Exception as e:
            logger.warning(f"[MilvusVectorAdapter] 检查集合存在失败 ({col_name}): {e}")
            return False

    def _ensure_collection(self, client: Any, col_name: str, vector_size: int) -> bool:
        try:
            if client.has_collection(col_name):
                return True
            schema = client.create_schema(auto_id=False, enable_dynamic_field=False)
            schema.add_field("id", DataType.VARCHAR, is_primary=True, max_length=64)
            schema.add_field("page_content", DataType.VARCHAR, max_length=65535)
            schema.add_field("metadata", DataType.JSON)
            schema.add_field("dense_vector", DataType.FLOAT_VECTOR, dim=vector_size)
            schema.add_field("sparse_vector", DataType.SPARSE_FLOAT_VECTOR)

            index_params = client.prepare_index_params()
            index_params.add_index(
                field_name="dense_vector",
                index_type="HNSW",
                metric_type="COSINE",
                params={"M": self.hnsw_m, "efConstruction": self.hnsw_ef_construct},
            )
            index_params.add_index(
                field_name="sparse_vector",
                index_type="SPARSE_INVERTED_INDEX",
                metric_type="IP",
            )
            client.create_collection(col_name, schema=schema, index_params=index_params)
            logger.info(f"✅ [MilvusVectorAdapter] 创建集合成功 (dense+sparse 双向量): {col_name}")
            return True
        except Exception as e:
            logger.error(f"[MilvusVectorAdapter] 创建集合失败 ({col_name}): {e}")
            return False

    # ------------------------------------------------------------------
    # 写入
    # ------------------------------------------------------------------
    def add_documents(
        self, storage_path: str, embeddings: Any, docs: List[Document]
    ) -> bool:
        if not docs:
            return True
        client = self._get_client()
        if not client or embeddings is None:
            return False

        col_name = path_to_collection_name(storage_path)
        try:
            texts = [doc.page_content for doc in docs]
            dense_vectors = embeddings.embed_documents(texts)
            if not dense_vectors:
                return False
            vector_size = len(dense_vectors[0])

            if not self._ensure_collection(client, col_name, vector_size):
                return False

            sparse_vectors = sparse_embedding_engine.embed_documents(texts)
            rows = []
            for doc, dense_vec, sparse_vec in zip(docs, dense_vectors, sparse_vectors):
                rows.append(
                    {
                        "id": stable_doc_id(col_name, doc.page_content),
                        "page_content": doc.page_content,
                        "metadata": doc.metadata,
                        "dense_vector": list(dense_vec),
                        "sparse_vector": sparse_vec,
                    }
                )
            client.insert(collection_name=col_name, data=rows)
            logger.info(f"✅ [MilvusVectorAdapter] 成功写入 {len(rows)} 条文档到集合 {col_name}")
            return True
        except Exception as e:
            logger.error(f"[MilvusVectorAdapter] 写入文档异常 ({col_name}): {e}")
            return False

    def add_document(self, storage_path: str, embeddings: Any, doc: Document) -> bool:
        return self.add_documents(storage_path, embeddings, [doc])

    # ------------------------------------------------------------------
    # 检索
    # ------------------------------------------------------------------
    @staticmethod
    def _extract_entity(hit: Any) -> Dict[str, Any]:
        """兼容 MilvusClient (dict 形式) 与 ORM Collection (对象形式) 的命中实体"""
        if isinstance(hit, dict):
            entity = hit.get("entity") or {}
        else:
            entity = getattr(hit, "entity", None) or {}
        if isinstance(entity, dict):
            return entity
        return {
            "page_content": getattr(entity, "page_content", "") or "",
            "metadata": getattr(entity, "metadata", None) or {},
        }

    @staticmethod
    def _extract_score(hit: Any) -> float:
        """兼容 score (RRF/相似度) 与 distance (MilvusClient dict) 两种键名"""
        if isinstance(hit, dict):
            raw = hit.get("score", hit.get("distance", 0.0))
        else:
            raw = getattr(hit, "score", None)
            if raw is None:
                raw = getattr(hit, "distance", 0.0)
        try:
            return float(raw)
        except (TypeError, ValueError):
            return 0.0

    def _parse_hits(self, hits: List[Any]) -> List[Tuple[Document, float]]:
        results: List[Tuple[Document, float]] = []
        for hit in hits:
            entity = self._extract_entity(hit)
            results.append(
                (
                    Document(
                        page_content=entity.get("page_content", ""),
                        metadata=entity.get("metadata", {}) or {},
                    ),
                    self._extract_score(hit),
                )
            )
        return results

    def _apply_cross_encoder(
        self, query: str, scored: List[Tuple[Document, float]], k: int
    ) -> List[Tuple[Document, float]]:
        """Cross-Encoder 精排级：重排融合候选并截回 k；API 未配置/失败时保持融合顺序"""
        try:
            # 惰性导入避免模块加载期依赖
            from app.core.rag.rag_fusion_ranker import rerank_hits_with_api_or_fallback_sync

            docs = [doc for doc, _ in scored]
            score_by_id = {id(doc): s for doc, s in scored}
            reranked = rerank_hits_with_api_or_fallback_sync(query, docs, limit=k)
            return [(doc, score_by_id.get(id(doc), 0.0)) for doc in reranked]
        except Exception as e:
            logger.warning(f"[MilvusVectorAdapter] Cross-Encoder 精排异常，保持融合顺序: {e}")
            return scored[:k]

    def search_with_score(
        self,
        storage_path: str,
        embeddings: Any,
        query: str,
        k: int = 4,
    ) -> List[Tuple[Document, float]]:
        client = self._get_client()
        if not client or embeddings is None:
            return []

        col_name = path_to_collection_name(storage_path)
        # Cross-Encoder 精排开启时超采 3 倍候选，融合后精排截回 k
        fetch_k = k * 3 if self.rerank_mode == "cross_encoder" else k
        try:
            if not client.has_collection(col_name):
                return []
            dense_query = embeddings.embed_query(query)
            sparse_query = sparse_embedding_engine.embed_query(query)

            # 优先双向量混合检索 (RRF/加权求和可切换，分数越大越相关)
            dense_req = AnnSearchRequest(
                data=[dense_query],
                anns_field="dense_vector",
                param={"metric_type": "COSINE"},
                limit=fetch_k,
            )
            sparse_req = AnnSearchRequest(
                data=[sparse_query],
                anns_field="sparse_vector",
                param={"metric_type": "IP"},
                limit=fetch_k,
            )
            response = client.hybrid_search(
                collection_name=col_name,
                reqs=[dense_req, sparse_req],
                ranker=self._build_ranker(),
                limit=fetch_k,
                output_fields=["page_content", "metadata"],
            )
            hits = response[0] if response and isinstance(response[0], list) else (response or [])
            scored = self._parse_hits(hits)
            if self.rerank_mode == "cross_encoder" and len(scored) > 1:
                scored = self._apply_cross_encoder(query, scored, k)
            return scored
        except Exception as hybrid_err:
            # 老版本 Milvus / hybrid 不可用时降级 dense-only
            logger.debug(f"[MilvusVectorAdapter] 混合检索不可用，降级 dense-only ({col_name}): {hybrid_err}")
            return self._search_dense_only(client, col_name, embeddings, query, k)

    def _search_dense_only(
        self,
        client: Any,
        col_name: str,
        embeddings: Any,
        query: str,
        k: int,
    ) -> List[Tuple[Document, float]]:
        try:
            if not client.has_collection(col_name):
                return []
            dense_query = embeddings.embed_query(query)
            response = client.search(
                collection_name=col_name,
                data=[dense_query],
                anns_field="dense_vector",
                limit=k,
                output_fields=["page_content", "metadata"],
            )
            hits = response[0] if response and isinstance(response[0], list) else (response or [])
            return self._parse_hits(hits)
        except Exception as e:
            logger.error(f"[MilvusVectorAdapter] 检索向量异常 ({col_name}): {e}")
            return []

    def search(
        self,
        storage_path: str,
        embeddings: Any,
        query: str,
        k: int = 4,
    ) -> List[Document]:
        scored = self.search_with_score(storage_path, embeddings, query, k=k)
        return [doc for doc, _ in scored]

    # ------------------------------------------------------------------
    # 删除与兼容
    # ------------------------------------------------------------------
    def delete_documents(self, storage_path: str, ids: List[str]) -> bool:
        client = self._get_client()
        if not client or not ids:
            return False
        col_name = path_to_collection_name(storage_path)
        try:
            client.delete(collection_name=col_name, ids=ids)
            return True
        except Exception as e:
            logger.error(f"[MilvusVectorAdapter] 删除文档异常 ({col_name}): {e}")
            return False

    def get_raw_store(self, storage_path: str, embeddings: Any) -> Optional[Any]:
        """接口对齐占位：Milvus 无 FAISS 式本地实例，经验库遗留路径将安全收到 None"""
        return None


milvus_vector_adapter = MilvusVectorAdapter()
