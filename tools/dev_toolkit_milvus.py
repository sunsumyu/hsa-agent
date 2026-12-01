"""
tools/dev_toolkit_milvus.py
===========================
Milvus 向量库诊断模块 (dense + sparse 混合向量存储)。
从 tools/dev_toolkit.py 拆出，保持主入口文件简洁并支持独立测试与导入。
"""

from __future__ import annotations

import os
import time
from typing import Any, Dict, List

from loguru import logger


def get_milvus_client():
    """获取 Milvus 向量库客户端（带导入护栏与连接容灾）"""
    try:
        from app.core.memory.milvus_vector_adapter import milvus_vector_adapter

        client = milvus_vector_adapter._get_client()
        if client is None:
            logger.error("[Milvus] 客户端不可用: pymilvus 未安装或连接初始化失败")
        return client
    except Exception as exc:
        logger.error(f"[Milvus] 获取客户端失败: {exc}")
        return None


def check_milvus_health() -> Dict[str, Any]:
    """检查 Milvus 连通性、服务版本与集合总数"""
    start = time.perf_counter()
    client = get_milvus_client()
    if not client:
        return {"status": "DOWN", "error": "无法建立连接 (docker compose up -d milvus, 端口 19530)"}
    try:
        collections = client.list_collections()
        latency_ms = round((time.perf_counter() - start) * 1000, 2)
        return {
            "status": "UP",
            "uri": os.getenv("MILVUS_URI", "http://localhost:19530"),
            "collections": len(collections),
            "latency_ms": latency_ms,
        }
    except Exception as exc:
        return {"status": "DOWN", "error": str(exc)}


def list_milvus_collections() -> List[Dict[str, Any]]:
    """列出全部集合及其实体数量"""
    client = get_milvus_client()
    if not client:
        return []
    try:
        rows: List[Dict[str, Any]] = []
        for name in client.list_collections():
            try:
                rows.append(
                    {"collection": name, "num_entities": client.get_collection_stats(name).get("row_count", "?")}
                )
            except Exception as exc:
                logger.debug(f"[Milvus] 读取集合 {name} 行数统计跳过: {exc}")
                rows.append({"collection": name, "num_entities": "?"})
        return rows
    except Exception as exc:
        logger.error(f"[Milvus] 列举集合失败: {exc}")
        return []


def milvus_roundtrip(collection: str = "argus_dev_toolkit_roundtrip") -> Dict[str, Any]:
    """端到端自检：写入 dense+sparse 文档 -> hybrid 检索 -> 清理集合"""
    client = get_milvus_client()
    if not client:
        return {"status": "FAIL", "error": "客户端不可用"}
    try:
        from langchain_core.documents import Document
        from app.core.memory.embedding import embedding_engine
        from app.core.memory.milvus_vector_adapter import MilvusVectorAdapter

        adapter = MilvusVectorAdapter()
        docs = [
            Document(page_content="药品限男性患者使用", metadata={"rule_id": "RT01"}),
            Document(page_content="诊疗项目需伴随检查", metadata={"rule_id": "RT02"}),
        ]
        ok = adapter.add_documents(collection, embedding_engine, docs)
        if not ok:
            return {"status": "FAIL", "error": "写入失败"}
        results = adapter.search_with_score(collection, embedding_engine, "男性用药限制", k=2)
        client.drop_collection(collection)
        return {
            "status": "PASS" if results else "WARN",
            "write": len(docs),
            "hybrid_hits": [
                {"content": doc.page_content[:30], "score": round(score, 4)}
                for doc, score in results
            ],
            "cleanup": f"已删除集合 {collection}",
        }
    except Exception as exc:
        return {"status": "FAIL", "error": str(exc)}
