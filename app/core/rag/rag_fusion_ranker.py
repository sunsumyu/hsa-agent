"""
app/core/rag/rag_fusion_ranker.py
=================================
RAG 多路召回融合、去重排序与结果渲染深模块（Deep Module）

职责：
- 基于路径与内容特征的候选集聚合与去重（保留高 score 项）
- 命中文档降序排序与 top-k 截断
- 检索报告文本结构化渲染（来源、层级、内容标注）
- 多模态文档内容提取与 fallback 读取
"""

from __future__ import annotations

import math
import os
import re
from collections import Counter
from typing import List, Dict, Any, Optional
from loguru import logger


def _get_item_metadata(item: Any) -> Dict[str, Any]:
    """统一读取候选项元数据：支持对象属性与 rag-pdf-project dict 契约。"""
    if isinstance(item, dict):
        nested = item.get("metadata")
        if isinstance(nested, dict):
            return nested
        return item
    meta = getattr(item, "metadata", None)
    return meta if isinstance(meta, dict) else {}


def _item_score(item: Any) -> float:
    """统一读取候选项得分：兼容对象 .score 与 dict['score']。"""
    raw = item.get("score", 0.0) if isinstance(item, dict) else getattr(item, "score", 0.0)
    try:
        return float(raw or 0.0)
    except (TypeError, ValueError):
        return 0.0


def _set_item_meta_field(item: Any, key: str, value: Any) -> None:
    """安全向候选项元数据写入评分字段（兼容 dict 与对象）。"""
    if isinstance(item, dict):
        nested = item.get("metadata")
        if isinstance(nested, dict):
            nested[key] = value
        else:
            item[key] = value
        return
    meta = getattr(item, "metadata", None)
    if isinstance(meta, dict):
        meta[key] = value


def _build_hit_uid(item: Any) -> str:
    """生成用于多路去重与 RRF 聚合的稳定文档标识。"""
    metadata = _get_item_metadata(item)
    cid = metadata.get("chunk_id") or (item.get("chunk_id") if isinstance(item, dict) else None)
    if cid is not None and str(cid).strip() != "":
        return f"cid:{cid}"
    heading_path = (
        metadata.get("heading_path")
        or metadata.get("hierarchy_path")
        or metadata.get("source")
        or ""
    )
    content = _item_text(item)
    return f"{heading_path}_{content[:50]}"


def _tokenize_for_bm25(text: str) -> List[str]:
    """轻量中英文混合分词：保留医保/药品编码与英文单词，中文采用双字切分+单字兜底。"""
    if not text:
        return []
    lower = text.lower()
    tokens: List[str] = re.findall(r"[a-z0-9][a-z0-9._-]*", lower)
    for segment in re.findall(r"[\u4e00-\u9fa5]+", lower):
        if len(segment) == 1:
            tokens.append(segment)
        else:
            tokens.extend(segment[i : i + 2] for i in range(len(segment) - 1))
            tokens.extend(segment)
    return tokens


def _score_bm25(
    query: str,
    hits: List[Any],
    k1: float = 1.5,
    b: float = 0.75,
) -> List[tuple[float, Any]]:
    """计算去重候选集合的 Okapi BM25 得分，按分数降序返回 (score, doc) 列表。"""
    if not hits or not query:
        return []

    unique_docs: Dict[str, Any] = {}
    for item in hits:
        uid = _build_hit_uid(item)
        if uid not in unique_docs:
            unique_docs[uid] = item

    docs_list = list(unique_docs.values())
    tokenized_docs = [
        _tokenize_for_bm25(_item_text(doc))
        for doc in docs_list
    ]
    n_docs = len(docs_list)
    avgdl = sum(len(t) for t in tokenized_docs) / max(n_docs, 1)

    df: Counter = Counter()
    doc_tfs: List[Counter] = []
    for tokens in tokenized_docs:
        tf = Counter(tokens)
        doc_tfs.append(tf)
        for term in tf:
            df[term] += 1

    query_tokens = _tokenize_for_bm25(query)
    scored: List[tuple[float, Any]] = []
    for doc, tokens, tf in zip(docs_list, tokenized_docs, doc_tfs):
        dl = len(tokens)
        score = 0.0
        for q_term in query_tokens:
            if q_term not in tf:
                continue
            freq = tf[q_term]
            doc_freq = df[q_term]
            idf = math.log((n_docs - doc_freq + 0.5) / (doc_freq + 0.5) + 1.0)
            denom = freq + k1 * (1.0 - b + b * (dl / max(avgdl, 1.0)))
            score += idf * (freq * (k1 + 1.0)) / max(denom, 1e-9)
        scored.append((score, doc))

    scored.sort(key=lambda pair: pair[0], reverse=True)
    return scored


def bm25_rank_hits(
    query: str,
    hits: List[Any],
    k1: float = 1.5,
    b: float = 0.75,
) -> List[Any]:
    """
    对候选文档集合执行 Okapi BM25 稀疏打分排序，弥补向量检索对医保编码与专有名词的不敏感。
    """
    if not hits or not query:
        return list(hits)
    return [doc for _, doc in _score_bm25(query, hits, k1=k1, b=b)]


def bm25_search_corpus(
    query: str,
    corpus: List[Any],
    limit: int = 10,
    k1: float = 1.5,
    b: float = 0.75,
) -> List[Any]:
    """
    在全量语料上执行独立 Okapi BM25 稀疏检索，仅返回正分命中并按 Top-limit 截断。
    用于突破 Dense 向量召回上限，确保冷门医保编码与专有名词可直接入池。
    """
    if not corpus or not query or limit <= 0:
        return []
    results: List[Any] = []
    for score, doc in _score_bm25(query, corpus, k1=k1, b=b):
        if score <= 0.0:
            break
        if isinstance(doc, dict):
            copied = dict(doc)
            copied["score"] = float(score)
        else:
            copied = doc.model_copy() if hasattr(doc, "model_copy") else doc
            try:
                copied.score = float(score)
            except Exception:
                pass
        results.append(copied)
        if len(results) >= limit:
            break
    return results


def rrf_fuse_ranked_lists(
    ranked_lists: List[List[Any]],
    k: int = 60,
    limit: int = 20,
) -> List[Any]:
    """
    倒数秩融合 (Reciprocal Rank Fusion, RRF)。
    公式: RRF_Score(d) = sum(1 / (k + rank_i(d)))，摆脱多路通道分值尺度差异。
    """
    if not ranked_lists or limit <= 0:
        return []

    rrf_scores: Dict[str, float] = {}
    doc_map: Dict[str, Any] = {}

    for hits in ranked_lists:
        if not hits:
            continue
        seen_in_list = set()
        for rank, item in enumerate(hits, start=1):
            uid = _build_hit_uid(item)
            if uid in seen_in_list:
                continue
            seen_in_list.add(uid)
            rrf_scores[uid] = rrf_scores.get(uid, 0.0) + 1.0 / (k + rank)
            if uid not in doc_map:
                doc_map[uid] = item

    sorted_uids = sorted(rrf_scores, key=rrf_scores.__getitem__, reverse=True)[:limit]
    fused: List[Any] = []
    for uid in sorted_uids:
        doc = doc_map[uid]
        _set_item_meta_field(doc, "rrf_score", round(rrf_scores[uid], 6))
        fused.append(doc)
    return fused


def _item_text(item: Any) -> str:
    """提取候选项文本：支持 dict（content/text/page_content）与对象（.content/.page_content）。"""
    if isinstance(item, dict):
        for key in ("content", "text", "page_content"):
            val = item.get(key)
            if val is not None:
                return str(val)
        return ""
    text = getattr(item, "content", None)
    if text is None:
        text = getattr(item, "page_content", None)
    return str(text) if text is not None else ""


def _is_dashscope_rerank_url(url: str) -> bool:
    lower = (url or "").lower()
    return "dashscope.aliyuncs.com" in lower or "text-rerank" in lower


def _is_ppio_rerank_url(url: str) -> bool:
    lower = (url or "").lower()
    return "ppio.com" in lower or "ppinfra.com" in lower


def _resolve_rerank_timeout(timeout: Optional[float]) -> float:
    """解析精排超时：显式传参优先，其次读 RERANK_TIMEOUT_S，默认 0.5s。"""
    if timeout is not None:
        return float(timeout)
    raw = os.getenv("RERANK_TIMEOUT_S", "").strip()
    if not raw:
        return 0.5
    try:
        val = float(raw)
        return val if val > 0 else 0.5
    except ValueError:
        return 0.5


def _build_rerank_payload(
    query: str,
    candidates: List[Any],
    limit: int,
    model: str,
    api_url: str = "",
) -> Dict[str, Any]:
    """构建 Cross-Encoder Rerank API 请求体（兼容 SiliconFlow/Cohere/Jina 与阿里云百炼 DashScope）"""
    docs = [_item_text(c) for c in candidates]
    top_n = min(limit, len(candidates))
    if _is_dashscope_rerank_url(api_url):
        return {
            "model": model,
            "input": {"query": query, "documents": docs},
            "parameters": {"top_n": top_n, "return_documents": False},
        }
    return {
        "model": model,
        "query": query,
        "documents": docs,
        "top_n": top_n,
    }


def _apply_rerank_results(
    data: Dict[str, Any],
    candidates: List[Any],
    limit: int,
) -> List[Any]:
    """按 relevance_score 降序应用 API 精排结果（兼容 results 与 DashScope output.results）"""
    results = data.get("results")
    if results is None and isinstance(data.get("output"), dict):
        results = data["output"].get("results")
    results = results or []
    if not results:
        logger.warning("[RerankAPI] 响应缺少 results 字段，降级使用融合排序结果")
        return None

    ranked: List[Any] = []
    for entry in sorted(results, key=lambda r: float(r.get("relevance_score", 0.0)), reverse=True):
        idx = entry.get("index")
        if isinstance(idx, int) and 0 <= idx < len(candidates):
            item = candidates[idx]
            _set_item_meta_field(item, "rerank_score", round(float(entry.get("relevance_score", 0.0)), 6))
            ranked.append(item)
        if len(ranked) >= limit:
            break

    return ranked or None


def _rerank_target_config(
    api_url: Optional[str],
    api_key: Optional[str],
    model: Optional[str],
) -> tuple:
    """解析精排 API 目标配置；URL 未配置返回 None"""
    target_url = (api_url if api_url is not None else os.getenv("RERANK_API_URL", "")).strip()
    if not target_url:
        return None
    target_key = (api_key if api_key is not None else os.getenv("RERANK_API_KEY", "")).strip()
    if not target_key and _is_dashscope_rerank_url(target_url):
        target_key = (os.getenv("BAILIAN_API_KEY", "") or os.getenv("DASHSCOPE_API_KEY", "")).strip()
    if not target_key and _is_ppio_rerank_url(target_url):
        target_key = os.getenv("PPIO_LLM_API_KEY", "").strip()
    default_model = "gte-rerank" if _is_dashscope_rerank_url(target_url) else (
        "baai/bge-reranker-v2-m3" if _is_ppio_rerank_url(target_url) else "BAAI/bge-reranker-v2-m3"
    )
    target_model = (model if model is not None else os.getenv("RERANK_MODEL", default_model)).strip()
    headers = {"Content-Type": "application/json"}
    if target_key:
        headers["Authorization"] = f"Bearer {target_key}"
    return target_url, target_model, headers


_ASYNC_RERANK_CLIENTS: Dict[int, tuple] = {}
_SYNC_RERANK_CLIENT: Optional[tuple] = None


def _get_async_rerank_client(httpx_mod: Any) -> Any:
    """按当前事件循环复用 Keep-Alive AsyncClient，消除每次精排的 TCP/TLS 握手开销。"""
    import asyncio

    loop = asyncio.get_running_loop()
    loop_id = id(loop)
    entry = _ASYNC_RERANK_CLIENTS.get(loop_id)
    if entry is not None:
        stored_cls, stored_client = entry
        if stored_cls is httpx_mod.AsyncClient and not getattr(stored_client, "is_closed", False):
            return stored_client
    client = httpx_mod.AsyncClient(timeout=5.0)
    _ASYNC_RERANK_CLIENTS[loop_id] = (httpx_mod.AsyncClient, client)
    return client


def _get_sync_rerank_client(httpx_mod: Any) -> Any:
    """复用同步 Keep-Alive Client，消除每次同步精排的 TCP/TLS 握手开销。"""
    global _SYNC_RERANK_CLIENT
    if _SYNC_RERANK_CLIENT is not None:
        stored_cls, stored_client = _SYNC_RERANK_CLIENT
        if stored_cls is httpx_mod.Client and not getattr(stored_client, "is_closed", False):
            return stored_client
    client = httpx_mod.Client(timeout=5.0)
    _SYNC_RERANK_CLIENT = (httpx_mod.Client, client)
    return client


def _score_pairs_local(query: str, texts: List[str], model_name: Optional[str] = None) -> List[float]:
    from app.core.rag.local_reranker import score_pairs_local

    return score_pairs_local(query, texts, model_name=model_name)


def _should_use_local_rerank(api_url: Optional[str]) -> bool:
    backend = os.getenv("RERANK_BACKEND", "api").strip().lower()
    if backend == "local":
        return True
    if backend == "auto":
        return not (api_url if api_url is not None else os.getenv("RERANK_API_URL", "")).strip()
    return False


def _rerank_local_sync(query: str, candidates: List[Any], limit: int, model: Optional[str] = None) -> List[Any]:
    pool = list(candidates[: max(limit, 12)])
    texts = [_item_text(it) for it in pool]
    try:
        scores = _score_pairs_local(query, texts, model_name=model)
        if len(scores) != len(pool):
            return candidates[:limit]
        scored = []
        for idx, (item, sc) in enumerate(zip(pool, scores)):
            _set_item_meta_field(item, "rerank_score", round(float(sc), 6))
            _set_item_meta_field(item, "rerank_backend", "local")
            scored.append((float(sc), -idx, item))
        scored.sort(key=lambda x: (x[0], x[1]), reverse=True)
        return [x[2] for x in scored[:limit]]
    except Exception as e:
        logger.warning(f"⚠️ [LocalRerank] 本地精排异常 ({e})，自动降级至原排序")
        return candidates[:limit]


async def rerank_hits_with_api_or_fallback(
    query: str,
    candidates: List[Any],
    limit: int = 5,
    api_url: Optional[str] = None,
    api_key: Optional[str] = None,
    model: Optional[str] = None,
    timeout: Optional[float] = None,
) -> List[Any]:
    """
    精排阶段：支持本地 Cross-Encoder（`RERANK_BACKEND=local`）或线上 API，异常时平滑降级为 RRF 顺序。
    """
    if not candidates or limit <= 0:
        return []

    if _should_use_local_rerank(api_url):
        import asyncio

        return await asyncio.to_thread(_rerank_local_sync, query, candidates, limit, model)

    config = _rerank_target_config(api_url, api_key, model)
    if config is None:
        return candidates[:limit]
    target_url, target_model, headers = config
    eff_timeout = _resolve_rerank_timeout(timeout)

    payload = _build_rerank_payload(query, candidates, limit, target_model, api_url=target_url)

    try:
        import httpx

        if isinstance(httpx.AsyncClient, type):
            client = _get_async_rerank_client(httpx)
            resp = await client.post(target_url, json=payload, headers=headers, timeout=eff_timeout)
        else:
            async with httpx.AsyncClient(timeout=eff_timeout) as client:
                resp = await client.post(target_url, json=payload, headers=headers)
        resp.raise_for_status()
        data = resp.json()

        ranked = _apply_rerank_results(data, candidates, limit)
        if ranked is None:
            return candidates[:limit]
        return ranked
    except Exception as e:
        logger.warning(f"⚠️ [RerankAPI] 线上精排调用失败或超时 ({e})，自动降级至 RRF 排序")
        return candidates[:limit]


def rerank_hits_with_api_or_fallback_sync(
    query: str,
    candidates: List[Any],
    limit: int = 5,
    api_url: Optional[str] = None,
    api_key: Optional[str] = None,
    model: Optional[str] = None,
    timeout: Optional[float] = None,
) -> List[Any]:
    """
    同步精排阶段：供 Milvus 等同步检索路径调用，行为与异步版一致——
    线上 Cross-Encoder 优先，未配置或超时/异常平滑降级为融合排序原序。
    """
    if not candidates or limit <= 0:
        return []

    if _should_use_local_rerank(api_url):
        return _rerank_local_sync(query, candidates, limit, model)

    config = _rerank_target_config(api_url, api_key, model)
    if config is None:
        return candidates[:limit]
    target_url, target_model, headers = config
    eff_timeout = _resolve_rerank_timeout(timeout)

    payload = _build_rerank_payload(query, candidates, limit, target_model, api_url=target_url)

    try:
        import httpx

        if isinstance(httpx.Client, type):
            client = _get_sync_rerank_client(httpx)
            resp = client.post(target_url, json=payload, headers=headers, timeout=eff_timeout)
        else:
            with httpx.Client(timeout=eff_timeout) as client:
                resp = client.post(target_url, json=payload, headers=headers)
        resp.raise_for_status()
        data = resp.json()

        ranked = _apply_rerank_results(data, candidates, limit)
        if ranked is None:
            return candidates[:limit]
        return ranked
    except Exception as e:
        logger.warning(f"⚠️ [RerankAPI] 同步精排调用失败或超时 ({e})，自动降级至融合排序原序")
        return candidates[:limit]


def deduplicate_and_rank_hits(hits: List[Any], limit: int = 5) -> List[Any]:
    """
    对多路召回的候选文档项进行基于标题路径与内容特征的去重，
    若重复则保留最高分项，最后按 score 降序排序并截断至 limit。
    """
    if not hits:
        return []

    agg_results: Dict[str, Any] = {}
    for item in hits:
        score = _item_score(item)
        uid = _build_hit_uid(item)
        if uid not in agg_results or score > _item_score(agg_results[uid]):
            agg_results[uid] = item

    sorted_hits = sorted(
        agg_results.values(),
        key=_item_score,
        reverse=True,
    )
    return sorted_hits[:limit]


def render_rag_report(sorted_hits: List[Any], expansion_count: int = 1) -> str:
    """将排序后的 RAG 命中项渲染为带确定性 [CITE:<id>] 锚点的结构化报告。"""
    if not sorted_hits:
        return "🔍 [RAG] 未在知识库中找到相关合规性依据。"

    from app.core.rag.citation_ledger import make_citation_id, make_content_hash

    formatted = [f"【RAG 专家检索报告 - 基于 {expansion_count} 组查询扩展】"]
    for i, item in enumerate(sorted_hits, 1):
        metadata = _get_item_metadata(item)
        source = str(metadata.get("source", "Unknown"))
        page_num = metadata.get("page_num")
        page_note = f" | 第{page_num}页" if page_num else ""
        path = str(metadata.get("heading_path") or metadata.get("hierarchy_path") or "ROOT")
        content_str = _item_text(item).strip()
        locator = f"{path}|p{page_num}" if page_num else path
        cid = str(metadata.get("citation_id") or make_citation_id("vector_rag", source, locator, content_str))
        chash = str(metadata.get("content_hash") or make_content_hash(content_str))
        formatted.append(
            f"{i}. [CITE:{cid}] [来源: {source}{page_note}] | [层级: {path}] | [哈希: {chash}]\n   内容: {content_str}\n"
        )

    formatted.append("（引用上述条文时请标注 [CITE:xxx] 编号与来源，严禁编造未召回条款）")
    return "\n".join(formatted)


def _format_extracted_tables_markdown(tables: List[Any]) -> str:
    """将提取的结构化表格格式化为 Markdown 表格附录块。"""
    blocks: List[str] = []
    for tbl in tables:
        headers = list(getattr(tbl, "headers", None) or [])
        rows = list(getattr(tbl, "rows", None) or [])
        if not headers:
            continue
        title = getattr(tbl, "table_number", "") or f"表{getattr(tbl, 'table_index', 1)}"
        page_num = getattr(tbl, "page_num", 1)
        end_page = getattr(tbl, "end_page", page_num)
        page_tag = f"[第{page_num}页]" if end_page == page_num else f"[第{page_num}-{end_page}页]"
        lines = [
            f"### {title} {page_tag}",
            "| " + " | ".join(headers) + " |",
            "| " + " | ".join("---" for _ in headers) + " |",
        ]
        for row in rows:
            padded = list(row) + [""] * max(0, len(headers) - len(row))
            lines.append("| " + " | ".join(padded[: len(headers)]) + " |")
        blocks.append("\n".join(lines))
    return "\n\n".join(blocks)


def _extract_pdf_with_fitz_structure(path: str) -> str:
    """使用 PyMuPDF 结构化提取 PDF 正文（含页码锚点、页眉页脚剥离与 Markdown 表格补充）。"""
    import fitz
    from app.core.documents.pdf_structure_extractor import extract_pdf_structure_with_fitz

    doc = fitz.open(path)
    try:
        content, structure, _ = extract_pdf_structure_with_fitz(doc, enable_ocr=False)
    finally:
        doc.close()

    if structure.tables:
        table_md = _format_extracted_tables_markdown(structure.tables)
        if table_md:
            content = f"{content}\n\n{table_md}".strip()
    return content


def extract_file_content(path: str) -> str:
    """
    从指定文件提取文本内容：PDF 优先走 PyMuPDF 结构化提取，其他格式优先 MarkItDown，失败降级 UTF-8 读取。
    """
    if not path or not os.path.exists(path):
        return ""

    if os.path.splitext(path)[1].lower() == ".pdf":
        try:
            content = _extract_pdf_with_fitz_structure(path)
            if content:
                return content
        except Exception as exc:
            logger.debug(f"[RAGFusionRanker] PyMuPDF structure extract fallback for {path}: {exc}")

    # 尝试使用 MarkItDown
    try:
        from markitdown import MarkItDown
        md = MarkItDown()
        result = md.convert(path)
        content = getattr(result, "text_content", "")
        if content:
            return content
    except Exception as exc:
        logger.debug(f"[RAGFusionRanker] MarkItDown parse fallback for {path}: {exc}")

    # Fallback: 基础文件读取
    try:
        with open(path, "r", encoding="utf-8", errors="ignore") as f:
            return f.read()
    except Exception as e:
        logger.warning(f"[RAGFileExtractor] 读取文件失败 {path}: {e}")
        return ""
