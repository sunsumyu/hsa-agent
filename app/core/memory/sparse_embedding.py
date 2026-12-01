"""
app/core/memory/sparse_embedding.py
===================================
[Matt Pocock Deep Module] 本地哈希 BM25 稀疏向量编码器 (Hashed Sparse Embedding)

核心职责：
1. 零模型下载、完全离线、跨进程确定性：为 Milvus SPARSE_FLOAT_VECTOR 生成稀疏权重向量。
2. 分词策略：CJK 单字 + 二元组、英文/数字小写词（风格对齐 hybrid_reranker 的关键词正则）。
3. 稳定哈希：zlib.crc32(token) 取模映射到固定维度空间。
   [红线] 严禁使用 Python 内建 hash() —— 其按进程加盐 (PYTHONHASHSEED)，重启后维度漂移。
4. 权重：亚线性词频 (1 + ln(tf)) + L2 归一化，输出 {维度索引: 权重} 稀疏字典，
   该格式被 pymilvus 原生接受。
"""

from __future__ import annotations

import math
import os
import re
import zlib
from typing import Dict, List
from loguru import logger


def _default_sparse_dim() -> int:
    """稀疏哈希空间维度，可用 MILVUS_SPARSE_DIM 环境变量覆盖"""
    try:
        return max(1024, int(os.getenv("MILVUS_SPARSE_DIM", str(1 << 18))))
    except (TypeError, ValueError):
        return 1 << 18


# CJK 连续片段整体捕获后拆单字+二元组；拉丁/数字取完整词 (>=2字符)
_TOKEN_RE = re.compile(r"[\u4e00-\u9fa5]+|[a-zA-Z0-9]{2,}")


def tokenize(text: str) -> List[str]:
    """将任意文本切分为稀疏编码用的确定性 token 序列"""
    if not text:
        return []
    tokens: List[str] = []
    for chunk in _TOKEN_RE.findall(text):
        if re.fullmatch(r"[\u4e00-\u9fa5]+", chunk):
            # CJK：单字 + 相邻二元组 (bigram 保留短语语义)
            tokens.extend(chunk)
            tokens.extend(chunk[i:i + 2] for i in range(len(chunk) - 1))
        else:
            tokens.append(chunk.lower())
    return tokens


class HashedBM25SparseEmbedding:
    """哈希 BM25 稀疏编码器：text -> {dim_index: weight}"""

    def __init__(self, dim: int = 0):
        self.dim = dim or _default_sparse_dim()
        logger.debug(f"[SparseEmbedding] 哈希稀疏编码器就绪 | 维度: {self.dim}")

    def _bucket(self, token: str) -> int:
        """稳定哈希分桶：crc32 跨进程/跨平台确定性"""
        return zlib.crc32(token.encode("utf-8")) % self.dim

    def embed_query(self, text: str) -> Dict[int, float]:
        """编码单条查询文本为稀疏向量字典"""
        return self._encode_one(text)

    def embed_documents(self, texts: List[str]) -> List[Dict[int, float]]:
        """批量编码文档为稀疏向量字典列表"""
        return [self._encode_one(t) for t in texts]

    def _encode_one(self, text: str) -> Dict[int, float]:
        tokens = tokenize(text)
        if not tokens:
            return {}

        # 亚线性词频加权
        tf: Dict[str, int] = {}
        for tok in tokens:
            tf[tok] = tf.get(tok, 0) + 1

        raw: Dict[int, float] = {}
        for tok, count in tf.items():
            bucket = self._bucket(tok)
            raw[bucket] = raw.get(bucket, 0.0) + (1.0 + math.log(count))

        # L2 归一化，保证查询与文档向量在同一量纲
        norm = math.sqrt(sum(v * v for v in raw.values()))
        if norm <= 0:
            return {}
        return {idx: round(v / norm, 6) for idx, v in raw.items()}


# 单例导出
sparse_embedding_engine = HashedBM25SparseEmbedding()
