"""
app/core/documents/document_tools.py
====================================
跨领域通用只读文档按需查阅工具集：
1. search_document：在已登记文档中检索关键词片段并定位页码；
2. read_document_pages：按页码范围精准翻页细读（单次上限 5 页）；
3. get_document_table：按表编号获取结构化 Markdown 表格。
"""

from __future__ import annotations

from langchain_core.tools import tool

from app.core.documents.document_store import document_store


@tool
def search_document(doc_id: str, query: str, top_k: int = 5) -> str:
    """在已解析的文档工作区中按关键词检索最相关页面片段，返回页码与摘要。"""
    doc = document_store.get(doc_id)
    if doc is None:
        return f"未找到文档 doc_id={doc_id}，请先上传或登记文档。"

    hits = document_store.search_pages(doc_id, query, top_k=top_k)
    if not hits:
        return f"在《{doc.filename}》(doc_id={doc_id}) 中未检索到与“{query}”相关的页面片段。"

    lines = [f"【文档检索结果《{doc.filename}》(doc_id={doc_id}) - 关键词「{query}」】"]
    for idx, hit in enumerate(hits, 1):
        lines.append(f"{idx}. [第{hit['page_num']}页 | 匹配度={hit['score']:.1f}]\n{hit['snippet']}")
    return "\n\n".join(lines)


@tool
def read_document_pages(doc_id: str, start_page: int, end_page: int = 0) -> str:
    """精准翻页细读已解析文档的指定页码区间（单次最多返回 5 页，防止上下文膨胀）。"""
    eff_end = start_page if end_page <= 0 else end_page
    res = document_store.read_pages(doc_id, start_page, eff_end, max_pages=5)
    if not res.get("found"):
        return f"未找到文档 doc_id={doc_id}，无法读取指定页。"

    note = "（已按单次最多 5 页上限截断）" if res.get("truncated") else ""
    header = (
        f"【文档页码细读《{res['filename']}》(doc_id={doc_id}) "
        f"第{res['start_page']}-{res['end_page']}页{note}】"
    )
    return f"{header}\n{res['content']}"


@tool
def get_document_table(doc_id: str, table_index: int) -> str:
    """按 1-based 表格编号提取已解析文档中的结构化表格并渲染为 Markdown。"""
    doc = document_store.get(doc_id)
    if doc is None:
        return f"未找到文档 doc_id={doc_id}，无法提取表格。"

    tbl = document_store.get_table(doc_id, table_index)
    if tbl is None:
        return f"文档《{doc.filename}》中不存在编号为 {table_index} 的结构化表格。"

    headers = tbl.get("headers") or []
    rows = tbl.get("rows") or []
    page_span = (
        f"第{tbl['page_num']}页"
        if tbl.get("end_page", tbl["page_num"]) == tbl["page_num"]
        else f"第{tbl['page_num']}-{tbl['end_page']}页"
    )
    title = tbl.get("table_number") or f"表{table_index}"
    if not headers:
        return f"【{title} | {page_span}】表格内容为空。"

    lines = [
        f"【结构化表格《{doc.filename}》- {title} | {page_span}】",
        "| " + " | ".join(headers) + " |",
        "| " + " | ".join("---" for _ in headers) + " |",
    ]
    for row in rows:
        padded = list(row) + [""] * max(0, len(headers) - len(row))
        lines.append("| " + " | ".join(padded[: len(headers)]) + " |")
    return "\n".join(lines)
