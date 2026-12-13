"""
app/core/memory/embedding.py
============================
[V177.1] 统一嵌入服务 (Unified Embedding Service)

支持两种模式（与 rag-pdf-project 环境变量契约对齐）：
1. 远程 OpenAI 兼容 /embeddings API：设置 `RAG_EMBED_BASE_URL`（+ `RAG_EMBED_API_KEY` / `RAG_EMBED_MODEL`）。
2. 本地 SentenceTransformer：默认走 `RAG_EMBED_MODEL`（未设置时默认 `paraphrase-multilingual-MiniLM-L12-v2`
   以兼容存量 384 维索引；可配置为 `BAAI/bge-small-zh-v1.5` 等，BGE 模型自动附加查询指令前缀）。
"""

import os
from typing import Any, List, Optional
from loguru import logger
from langchain_core.embeddings import Embeddings

DEFAULT_EMBED_MODEL = "paraphrase-multilingual-MiniLM-L12-v2"
BGE_QUERY_INSTRUCTION = "为这个句子生成表示以用于检索相关文章："
_DEFAULT_EMBED_TIMEOUT = 60.0


def _infer_fallback_dim(model_name: str, loaded_model: Any = None) -> int:
    """推断兜底向量维度，优先读取显式配置或已加载模型维度。"""
    raw_dim = os.getenv("RAG_EMBED_DIM", "").strip()
    if raw_dim:
        try:
            dim = int(raw_dim)
            if dim > 0:
                return dim
        except ValueError as exc:
            logger.debug(f"[MemoryHub] 忽略无效的 RAG_EMBED_DIM={raw_dim!r}: {exc}")

    if loaded_model is not None and hasattr(loaded_model, "get_sentence_embedding_dimension"):
        try:
            dim = loaded_model.get_sentence_embedding_dimension()
            if isinstance(dim, int) and dim > 0:
                return dim
        except Exception as exc:
            logger.debug(f"[MemoryHub] 读取模型维度失败，回退推断: {exc}")

    lowered = (model_name or "").lower()
    if "bge-small" in lowered:
        return 512
    if "bge-base" in lowered:
        return 768
    if "bge-large" in lowered or "bge-m3" in lowered:
        return 1024
    return 384


def _is_bge_model(model_name: str) -> bool:
    return "bge-" in (model_name or "").lower()


class LocalEmbeddingEngine(Embeddings):
    """统一嵌入引擎：支持本地 SentenceTransformer 与远程 OpenAI 兼容 /embeddings API。"""

    _instance = None

    def __new__(cls, *args, **kwargs):
        if cls._instance is None:
            cls._instance = super(LocalEmbeddingEngine, cls).__new__(cls)
            cls._instance._initialized = False
        return cls._instance

    def __init__(self, model_name: Optional[str] = None):
        if self._initialized:
            return
        self._explicit_model_name = model_name
        self.model = None
        self._loaded_model_name: Optional[str] = None
        self._load_attempted_for: Optional[str] = None
        self._initialized = True

    @property
    def model_name(self) -> str:
        if self._explicit_model_name:
            return self._explicit_model_name
        return os.getenv("RAG_EMBED_MODEL", "").strip() or DEFAULT_EMBED_MODEL

    @property
    def api_base_url(self) -> str:
        return os.getenv("RAG_EMBED_BASE_URL", "").strip().rstrip("/")

    @property
    def dimension(self) -> int:
        return _infer_fallback_dim(self.model_name, self.model)

    def _is_offline_bypass(self) -> bool:
        return (
            os.getenv("DISABLE_LOCAL_EMBEDDING", "").lower() in ("true", "1")
            or os.getenv("HF_HUB_OFFLINE") == "1"
        )

    def _ensure_model(self):
        target_model = self.model_name
        if self._load_attempted_for == target_model:
            return
        self._load_attempted_for = target_model
        if self._is_offline_bypass():
            logger.info("⚡ [MemoryHub] 检测到离线模式，自动旁路跳过本地大模型加载。")
            self.model = None
            self._loaded_model_name = None
            return
        # [V4.5.4] 延迟加载：避免在模块导入时同步加载大模型导致主进程与测试死锁
        try:
            from sentence_transformers import SentenceTransformer

            self.model = SentenceTransformer(target_model)
            self._loaded_model_name = target_model
            logger.info(f"✅ [MemoryHub] 本地嵌入模型加载成功: {target_model}")
        except Exception as e:
            logger.warning(f"⚠️ 嵌入模型加载失败，进入 Mock 模式: {e}")
            self.model = None
            self._loaded_model_name = None

    def _post_remote_embeddings(self, texts: List[str]) -> Optional[List[List[float]]]:
        """调用 OpenAI 兼容 /embeddings 接口；失败时返回 None 以触发平滑降级。"""
        base_url = self.api_base_url
        if not base_url:
            return None

        url = base_url if base_url.endswith("/embeddings") else f"{base_url}/embeddings"
        headers = {"Content-Type": "application/json"}
        api_key = os.getenv("RAG_EMBED_API_KEY", "").strip()
        if api_key:
            headers["Authorization"] = f"Bearer {api_key}"

        payload: dict[str, Any] = {"input": texts}
        env_model = os.getenv("RAG_EMBED_MODEL", "").strip()
        if self._explicit_model_name or env_model:
            payload["model"] = self.model_name

        try:
            timeout = float(os.getenv("RAG_EMBED_TIMEOUT", str(_DEFAULT_EMBED_TIMEOUT)))
        except ValueError:
            timeout = _DEFAULT_EMBED_TIMEOUT

        try:
            import httpx

            with httpx.Client(timeout=timeout) as client:
                resp = client.post(url, json=payload, headers=headers)
                resp.raise_for_status()
                data = resp.json()
            items = sorted(data["data"], key=lambda d: d["index"])
            return [item["embedding"] for item in items]
        except Exception as e:
            logger.warning(f"⚠️ [MemoryHub] 远程 Embedding API 调用失败，降级为零向量: {e}")
            return None

    def embed_query(self, text: str) -> List[float]:
        if self.api_base_url:
            remote = self._post_remote_embeddings([text])
            if remote:
                return remote[0]
            return [0.0] * self.dimension

        self._ensure_model()
        if not self.model:
            return [0.0] * self.dimension
        if _is_bge_model(self.model_name):
            encoded = self.model.encode(
                [BGE_QUERY_INSTRUCTION + text], normalize_embeddings=True
            )[0]
            return encoded.tolist()
        return self.model.encode(text).tolist()

    def embed_documents(self, texts: List[str]) -> List[List[float]]:
        if not texts:
            return []
        if self.api_base_url:
            remote = self._post_remote_embeddings(texts)
            if remote:
                return remote
            return [[0.0] * self.dimension] * len(texts)

        self._ensure_model()
        if not self.model:
            return [[0.0] * self.dimension] * len(texts)
        if _is_bge_model(self.model_name):
            return self.model.encode(texts, normalize_embeddings=True).tolist()
        return self.model.encode(texts).tolist()


# 单例导出
embedding_engine = LocalEmbeddingEngine()
