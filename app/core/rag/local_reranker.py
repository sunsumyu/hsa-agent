"""
app/core/rag/local_reranker.py
==============================
本地 Cross-Encoder 精排器（惰性加载 `BAAI/bge-reranker-base`，零公网 RTT）。

说明：
- 默认优先读取本机 HuggingFace 缓存（`local_files_only=True`），避免在线拉取阻塞；
- 输出经 sigmoid 归一化至 `[0, 1]`，与线上 Rerank API 契约保持一致；
- 按需在调用时导入 `torch` / `transformers`，保证无 GPU/精排依赖的 CI 环境零导入开销。
"""

from __future__ import annotations

import os
from typing import Any, Dict, List, Optional, Tuple

from loguru import logger

DEFAULT_LOCAL_RERANK_MODEL = "BAAI/bge-reranker-base"
_MODEL_CACHE: Dict[str, Tuple[Any, Any]] = {}


def _load_local_model(model_name: str) -> Tuple[Any, Any]:
    cached = _MODEL_CACHE.get(model_name)
    if cached is not None:
        return cached

    from transformers import AutoModelForSequenceClassification, AutoTokenizer

    logger.info(f"⚡ [LocalRerank] 正在加载本地精排模型: {model_name}")
    tokenizer = AutoTokenizer.from_pretrained(model_name, local_files_only=True)
    model = AutoModelForSequenceClassification.from_pretrained(model_name, local_files_only=True)
    model.eval()
    _MODEL_CACHE[model_name] = (tokenizer, model)
    return tokenizer, model


def score_pairs_local(
    query: str,
    texts: List[str],
    model_name: Optional[str] = None,
    *,
    max_length: int = 512,
) -> List[float]:
    """批量计算 `(query, doc)` 相关性得分（sigmoid 归一化至 `[0, 1]`）。"""
    if not texts:
        return []

    import torch

    target_model = (model_name or os.getenv("LOCAL_RERANK_MODEL", DEFAULT_LOCAL_RERANK_MODEL)).strip()
    tokenizer, model = _load_local_model(target_model)

    pairs = [[query, str(t or "")] for t in texts]
    with torch.inference_mode():
        inputs = tokenizer(
            pairs,
            padding=True,
            truncation=True,
            max_length=max_length,
            return_tensors="pt",
        )
        logits = model(**inputs, return_dict=True).logits.view(-1).float()
        scores = torch.sigmoid(logits).tolist()
    return [round(float(s), 6) for s in scores]


__all__ = ["DEFAULT_LOCAL_RERANK_MODEL", "score_pairs_local"]
