"""
app/skills/law_rag_tools.py
===========================
[V180.0] 法规知识库检索工具（对接 rag-pdf-project 法规 RAG 服务）

外部依赖：rag-pdf-project 的法规检索服务（FastAPI，默认 127.0.0.1:8765），
以 1819 部国家法律法规（宪法/法律/行政法规/司法解释）为语料，提供
TF-IDF + 语义(BGE) + 表格三路混合检索。服务地址经 LAW_RAG_BASE_URL 配置。

与内置 query_knowledge_base（语义记忆库）的区别：本工具检索的是**法规原文
条文库**，返回带 <分类>/<法规名> 与页码的条文出处，用于审计判定的政策对齐
依据（Policy Compliance）。二者互补：经验/政策解读查记忆库，法条原文查本库。
"""

import os
from typing import Optional

import httpx
from langchain_core.tools import tool
from loguru import logger

DEFAULT_LAW_RAG_URL = "http://127.0.0.1:8765"
CONTENT_MAX_CHARS = 600  # 单条条文截断，防止多命中撑爆 Agent Context

# 分类 → source 前缀过滤（法规库 chunk 的 source 形如 "法律/xxx.pdf"）
VALID_CATEGORIES = {"法律", "行政法规", "司法解释", "宪法"}

_http_client: Optional[httpx.AsyncClient] = None
_local_adapter: Optional[object] = None


def _get_local_law_adapter():
    """惰性获取共享 RagPdfIndexAdapter 单例（复用 59k 法律库 + 时空/部门法守卫）。"""
    global _local_adapter
    if _local_adapter is None:
        from app.core.rag.rag_pdf_adapter import RagPdfIndexAdapter

        _local_adapter = RagPdfIndexAdapter()
    return _local_adapter


def has_local_law_index() -> bool:
    """检查本地 rag-pdf-project 法律向量索引是否就绪。"""
    try:
        adapter = _get_local_law_adapter()
        return (adapter._index_dir / "dense.npy").exists()
    except Exception:
        return False


def _memory_item_to_law_hit(item) -> dict:
    """将 MemoryItem 转为 `_render_law_report` 所需字典格式。"""
    meta = dict(getattr(item, "metadata", None) or {})
    source = str(meta.get("source") or "Unknown")
    return {
        "text": str(getattr(item, "content", "") or ""),
        "score": float(getattr(item, "score", 0.0) or 0.0),
        "source": source,
        "page_num": meta.get("page_num"),
        "metadata": meta,
    }


async def query_law_via_local_adapter(
    query: str,
    *,
    top_k: int = 5,
    category: Optional[str] = None,
) -> str:
    """通过共享 RagPdfIndexAdapter + retrieve_hybrid_expanded_hits 执行本地法律检索。"""
    bounded_k = max(1, min(int(top_k), 20))
    source_filter = f"{category.strip()}/" if category and category.strip() in VALID_CATEGORIES else None
    adapter = _get_local_law_adapter()
    items = await adapter.search_hybrid_expanded(
        query,
        limit=bounded_k,
        enable_bm25=True,
        enable_mqe=False,
        enable_hyde=False,
        source_filter=source_filter,
        use_rerank_api=True,
        enable_legal_guard=True,
    )
    payload = {
        "text_results": [_memory_item_to_law_hit(it) for it in (items or [])],
        "table_results": [],
    }
    return _render_law_report(payload, query, bounded_k)


def _client() -> httpx.AsyncClient:
    """共享异步 HTTP 客户端（照 LLMFactory 连接池模式，复用长连接）"""
    global _http_client
    if _http_client is None or _http_client.is_closed:
        _http_client = httpx.AsyncClient(
            timeout=httpx.Timeout(30.0, connect=5.0),
            limits=httpx.Limits(max_connections=20, max_keepalive_connections=5),
        )
    return _http_client


def _truncate_law_text(raw_text: Optional[str]) -> str:
    """规范化并按上限截断法规条文或表格文本。"""
    text = (raw_text or "").strip()
    if len(text) > CONTENT_MAX_CHARS:
        return text[:CONTENT_MAX_CHARS] + "…"
    return text


def _relax_filter_steps(filters: dict) -> list[tuple[dict, str]]:
    """细粒度元数据过滤零命中时的降级序列：先保 doc_domain，再退回全库现行有效法规。"""
    if not filters:
        return []
    steps: list[tuple[dict, str]] = []
    if "doc_domain" in filters and len(filters) > 1:
        domain = filters["doc_domain"]
        steps.append(({"doc_domain": domain}, f"细粒度过滤未命中，已自动放宽至法域「{domain}」"))
    desc = ", ".join(f"{k}={v}" for k, v in filters.items())
    steps.append(({}, f"结构化过滤（{desc}）未命中，已自动放宽至全库现行有效法规"))
    return steps


def _format_hit_identity(hit: dict, source: str, page_note: str) -> str:
    """拼装法规独立身份标签，防止多部法规相似条款的数字/比例被跨法拼接。"""
    meta = hit.get("metadata") or {}
    parts: list[str] = []
    doc_title = (meta.get("doc_title") or "").strip()
    if doc_title:
        parts.append(f"法规: {doc_title}")
    version_date = (meta.get("version_date") or "").strip()
    if version_date:
        parts.append(f"版本: {version_date}")
    hierarchy = (meta.get("hierarchy_path") or meta.get("chapter") or "").strip()
    if hierarchy:
        parts.append(f"层级: {hierarchy}")
    parts.append(f"来源: {source}{page_note}")
    return " | ".join(parts)


def _render_law_report(
    payload: dict,
    query: str,
    top_k: int,
    relax_note: Optional[str] = None,
) -> str:
    """把 /api/search 响应渲染为带 [CITE:<id>] 锚点的法规条文报告（对齐 render_rag_report 风格）"""
    text_hits = payload.get("text_results") or []
    table_hits = payload.get("table_results") or []

    if not text_hits and not table_hits:
        return (
            "🔍 [法规库] 未在法规库中找到相关条文。"
            "可尝试调整关键词（法条术语/条款编号），或指定分类重查："
            + "、".join(sorted(VALID_CATEGORIES))
            + "。"
        )

    from app.core.rag.citation_ledger import make_citation_id, make_content_hash

    lines = [f"【法规库检索报告 - 「{query}」 Top {min(top_k, len(text_hits))} 条命中】"]
    if relax_note:
        lines.append(f"ℹ️ [过滤降级] {relax_note}")
    top1_rerank = ((text_hits[0].get("metadata") or {}) if text_hits else {}).get("rerank_score")
    if top1_rerank is not None:
        try:
            threshold = float(os.getenv("RERANK_SLOW_FALLBACK_THRESHOLD", "0.15"))
            val = float(top1_rerank)
            if 0.0 <= val <= 1.0 and val < threshold:
                lines.append(
                    f"⚠️ [低置信度: {val:.3f}] 当前全库检索匹配度较低（可能存在生活化表述或案由歧义），"
                    "请先确认法律关系后指定 doc_title/doc_domain 精准重查，或向用户反问澄清。"
                )
        except (TypeError, ValueError):
            pass
    for i, hit in enumerate(text_hits, 1):
        source = hit.get("source", "Unknown")
        page = hit.get("page_num")
        page_note = f" | 第{page}页" if page else ""
        identity = _format_hit_identity(hit, source, page_note)
        content = _truncate_law_text(hit.get("text"))
        cid = make_citation_id("law_rag", source, str(page or ""), content)
        chash = make_content_hash(content)
        lines.append(f"{i}. [CITE:{cid}] [{identity}] | [哈希: {chash}]\n   条文: {content}\n")

    for j, tb in enumerate(table_hits[:2], 1):
        header = (tb.get("header") or "").strip()
        source = tb.get("source", "Unknown")
        page = tb.get("page_num")
        page_note = f" | 第{page}页" if page else ""
        text = _truncate_law_text(tb.get("text"))
        cid = make_citation_id("law_rag", source, f"{page or ''}|{header}", text)
        chash = make_content_hash(text)
        lines.append(f"[表{j}] [CITE:{cid}] [来源: {source}{page_note} | 表头: {header}] | [哈希: {chash}]\n   表格: {text}\n")

    lines.append(
        "（引用上述条文时请标注 [CITE:xxx] 编号、法规名称与页码；"
        "若命中多部法规或相似条款，请按法规名称分条独立列示各自适用条件与数字/比例/期限，严禁跨法规合并或混用数字。）"
    )
    return "\n".join(lines)


@tool
async def query_law_database(
    query: str,
    top_k: int = 5,
    category: Optional[str] = None,
    doc_domain: Optional[str] = None,
    doc_title: Optional[str] = None,
    chapter: Optional[str] = None,
    concept_tags: Optional[str] = None,
    prefer_local: bool = False,
) -> str:
    """
    [V180.0] 检索国家法律法规原文条文库（1819 部：宪法/法律/行政法规/司法解释）。
    当审计判定需要引用法律条文原文作为政策对齐依据（Policy Compliance）时必须调用此工具，
    例如：骗保处罚依据、基金使用监督管理条例条款、个人信息处理合规要求等。
    - query: 法规检索词（建议用法条术语/关键词，如"骗保 法律责任 处罚"）
    - category: 可选法规分类过滤，仅限：法律 / 行政法规 / 司法解释 / 宪法；不传则全库检索
    - doc_domain: 可选法域过滤（如 民商合同 / 劳动社保 / 医疗医保 / 交通建设）
    - doc_title: 可选法规名称过滤（如 城镇房屋租赁合同 / 公司法）
    - chapter: 可选章节过滤（如 第三章 / 违约责任）
    - concept_tags: 可选条款概念标签（如 法律责任 / 免责条款）
    - top_k: 返回条文数，默认 5
    若问题涉及多个独立法律关系（如同时涉及未签合同、工伤与违法解除），请拆分为多个单一主题并发调用本工具。
    返回带法规名称与页码的条文出处，回答中引用时必须标注来源。
    """
    if category and category.strip() and category.strip() not in VALID_CATEGORIES:
        return (
            f"⚠️ [法规库] 无效分类「{category}」。可用分类："
            + "、".join(sorted(VALID_CATEGORIES))
            + "。"
        )

    backend_mode = os.getenv("LAW_RAG_BACKEND", "").strip().lower()
    if backend_mode == "local" or (prefer_local and backend_mode != "http" and has_local_law_index()):
        report = await query_law_via_local_adapter(query, top_k=top_k, category=category)
        logger.info(f"📖 [法规库/Local] 「{query}」 命中报告已生成 ({len(report)} chars)")
        return report

    base_url = os.getenv("LAW_RAG_BASE_URL", DEFAULT_LAW_RAG_URL).rstrip("/")
    body: dict = {"query": query, "top_k": max(1, min(int(top_k), 20)), "mode": "hybrid"}
    if category and category.strip() in VALID_CATEGORIES:
        body["source"] = f"{category.strip()}/"

    filters: dict = {}
    if doc_domain and doc_domain.strip():
        filters["doc_domain"] = doc_domain.strip()
    if doc_title and doc_title.strip():
        filters["doc_title"] = doc_title.strip()
    if chapter and chapter.strip():
        filters["chapter"] = chapter.strip()
    if concept_tags and concept_tags.strip():
        filters["concept_tags"] = concept_tags.strip()
    if filters:
        body["filters"] = filters

    relax_note: Optional[str] = None
    try:
        resp = await _client().post(f"{base_url}/api/search", json=body)
        resp.raise_for_status()
        payload = resp.json()
        if filters and not (payload.get("text_results") or payload.get("table_results")):
            for next_filters, note in _relax_filter_steps(filters):
                retry_body = {k: v for k, v in body.items() if k != "filters"}
                if next_filters:
                    retry_body["filters"] = next_filters
                retry_resp = await _client().post(f"{base_url}/api/search", json=retry_body)
                retry_resp.raise_for_status()
                retry_payload = retry_resp.json()
                if retry_payload.get("text_results") or retry_payload.get("table_results"):
                    payload = retry_payload
                    relax_note = note
                    break
    except Exception as e:
        logger.error(f"❌ [法规库] 检索服务调用失败: {e}")
        return (
            f"⚠️ [法规库] 检索服务不可达（{base_url}）：{e}。"
            "请确认法规 RAG 服务已启动（rag-pdf-project: python -m python.rpc_server.server，"
            "RAG_OUTPUT_DIR/RAG_INDEX_DIR 指向法规语料目录）。"
        )

    report = _render_law_report(payload, query, body["top_k"], relax_note=relax_note)
    logger.info(f"📖 [法规库] 「{query}」 命中报告已生成 ({len(report)} chars)")
    return report


async def get_law_rag_health() -> dict:
    """法规服务连通性探针（供系统配置/诊断页使用）"""
    base_url = os.getenv("LAW_RAG_BASE_URL", DEFAULT_LAW_RAG_URL).rstrip("/")
    try:
        resp = await _client().get(f"{base_url}/api/health", timeout=5.0)
        return {"url": base_url, "status": resp.json().get("status", "unknown")}
    except Exception as e:
        return {"url": base_url, "status": "unreachable", "error": str(e)}


__all__ = [
    "query_law_database",
    "query_law_via_local_adapter",
    "has_local_law_index",
    "get_law_rag_health",
]
