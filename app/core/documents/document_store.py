"""
app/core/documents/document_store.py
====================================
会话级结构化文档工作空间与长短文档渐进式上下文构建器：
1. 按页存储解析后的结构化文档（LRU 缓存 + 线程安全）；
2. 提供关键词检索（search_pages）、限量翻页（read_pages）、表号取表（get_table）；
3. 基于 Token 阈值执行长短文档双模路由（短文档直通 / 长文档目录大纲+按需翻页）。
"""

from __future__ import annotations

import hashlib
import re
import threading
from collections import OrderedDict
from typing import Any, Dict, List, Optional

from pydantic import BaseModel, Field

from app.core.context.turn_history_compactor import estimate_tokens
from app.core.documents.pdf_structure_extractor import (
    DocumentStructureMetadata,
    extract_text_structure_metadata,
)

_PAGE_SPLIT_RE = re.compile(r"(?m)^\[第(\d+)页\]\s*$")


class StoredDocument(BaseModel):
    """已登记到工作空间的结构化文档快照。"""

    doc_id: str
    filename: str
    page_count: int = 1
    pages_text: Dict[int, str] = Field(default_factory=dict)
    structure: DocumentStructureMetadata = Field(default_factory=DocumentStructureMetadata)
    approx_tokens: int = 0
    raw_text: str = ""


def _split_pages_text(raw_text: str) -> Dict[int, str]:
    """按 [第N页] 锚点拆分逐页正文；无锚点时整篇归为第 1 页。"""
    text = (raw_text or "").strip()
    if not text:
        return {1: ""}

    matches = list(_PAGE_SPLIT_RE.finditer(text))
    if not matches:
        return {1: text}

    pages: Dict[int, str] = {}
    for idx, match in enumerate(matches):
        page_num = int(match.group(1))
        start = match.end()
        end = matches[idx + 1].start() if idx + 1 < len(matches) else len(text)
        body = text[start:end].strip()
        if page_num in pages and body:
            pages[page_num] = f"{pages[page_num]}\n{body}".strip()
        else:
            pages[page_num] = body
    return pages or {1: text}


def _tokenize_query(query: str) -> List[str]:
    """提取中英文检索词元（英文单词 + 中文连续词段及其双字切片）。"""
    lower = (query or "").strip().lower()
    if not lower:
        return []
    tokens = re.findall(r"[a-z0-9][a-z0-9._-]*", lower)
    for seg in re.findall(r"[\u4e00-\u9fa5]+", lower):
        if len(seg) <= 2:
            tokens.append(seg)
        else:
            tokens.append(seg)
            tokens.extend(seg[i : i + 2] for i in range(len(seg) - 1))
    return list(dict.fromkeys(tokens))


def _pick_best_page_hit(page_text: str, query: str, terms: List[str]) -> Optional[Dict[str, Any]]:
    """计算单页命中得分并定位最佳匹配片段。"""
    if not page_text:
        return None
    lower_page = page_text.lower()
    q_clean = (query or "").strip().lower()
    exact_bonus = 5.0 if q_clean and q_clean in lower_page else 0.0
    term_hits = sum(1 for t in terms if t in lower_page)
    score = exact_bonus + float(term_hits)
    if score <= 0.0:
        return None

    lines = [ln.strip() for ln in page_text.splitlines() if ln.strip()]
    best_idx = 0
    best_line_score = -1.0
    for idx, ln in enumerate(lines):
        ln_low = ln.lower()
        ln_score = (5.0 if q_clean and q_clean in ln_low else 0.0) + sum(1 for t in terms if t in ln_low)
        if ln_score > best_line_score:
            best_line_score = ln_score
            best_idx = idx

    window = "\n".join(lines[max(0, best_idx - 1) : min(len(lines), best_idx + 3)])
    return {"score": score, "snippet": window[:400]}


class DocumentStore:
    """线程安全的 LRU 文档工作空间。"""

    def __init__(self, max_docs: int = 64):
        self.max_docs = max(1, int(max_docs))
        self._docs: OrderedDict[str, StoredDocument] = OrderedDict()
        self._lock = threading.Lock()

    def register(
        self,
        filename: str,
        raw_text: str,
        *,
        structure: Optional[DocumentStructureMetadata] = None,
        doc_id: Optional[str] = None,
    ) -> StoredDocument:
        """登记文档并缓存逐页索引与结构化元数据。"""
        text = (raw_text or "").strip()
        resolved_id = doc_id
        if not resolved_id:
            digest = hashlib.sha256(f"{filename}:{text[:1024]}".encode("utf-8")).hexdigest()[:10]
            resolved_id = f"doc_{digest}"

        pages_text = _split_pages_text(text)
        resolved_structure = structure or extract_text_structure_metadata(text)
        page_count = max(len(pages_text), max(pages_text.keys(), default=1))
        stored = StoredDocument(
            doc_id=resolved_id,
            filename=filename or "document.txt",
            page_count=page_count,
            pages_text=pages_text,
            structure=resolved_structure,
            approx_tokens=estimate_tokens(text),
            raw_text=text,
        )

        with self._lock:
            if resolved_id in self._docs:
                self._docs.move_to_end(resolved_id)
            self._docs[resolved_id] = stored
            while len(self._docs) > self.max_docs:
                self._docs.popitem(last=False)
        return stored

    def get(self, doc_id: str) -> Optional[StoredDocument]:
        """按 doc_id 获取已登记文档并刷新 LRU 顺序。"""
        with self._lock:
            doc = self._docs.get(doc_id)
            if doc is not None:
                self._docs.move_to_end(doc_id)
            return doc

    def search_pages(self, doc_id: str, query: str, top_k: int = 5) -> List[Dict[str, Any]]:
        """在指定文档的逐页内容中检索最相关片段。"""
        doc = self.get(doc_id)
        if doc is None:
            return []
        terms = _tokenize_query(query)
        if not terms:
            return []

        hits: List[Dict[str, Any]] = []
        for page_num in sorted(doc.pages_text):
            matched = _pick_best_page_hit(doc.pages_text[page_num], query, terms)
            if matched is not None:
                hits.append({"page_num": page_num, **matched})
        hits.sort(key=lambda item: (-item["score"], item["page_num"]))
        return hits[: max(1, int(top_k))]

    def read_pages(
        self,
        doc_id: str,
        start_page: int,
        end_page: int,
        *,
        max_pages: int = 5,
    ) -> Dict[str, Any]:
        """按页码区间读取文档内容，强制限制单次最大页数。"""
        doc = self.get(doc_id)
        if doc is None:
            return {"found": False, "doc_id": doc_id, "content": ""}

        limit = max(1, int(max_pages))
        s_page = max(1, int(start_page))
        e_page = max(s_page, int(end_page) if end_page else s_page)
        e_page = min(e_page, doc.page_count)
        s_page = min(s_page, doc.page_count)

        truncated = (e_page - s_page + 1) > limit
        eff_end = min(e_page, s_page + limit - 1)
        chunks = [f"[第{p}页]\n{doc.pages_text.get(p, '')}" for p in range(s_page, eff_end + 1)]
        return {
            "found": True,
            "doc_id": doc.doc_id,
            "filename": doc.filename,
            "start_page": s_page,
            "end_page": eff_end,
            "truncated": truncated,
            "content": "\n\n".join(chunks).strip(),
        }

    def get_table(self, doc_id: str, table_index: int) -> Optional[Dict[str, Any]]:
        """按 1-based 表编号获取文档结构化表格。"""
        doc = self.get(doc_id)
        if doc is None:
            return None
        for idx, tbl in enumerate(doc.structure.tables, 1):
            if tbl.table_index == table_index or idx == table_index:
                return tbl.model_dump()
        return None

    def build_progressive_context(
        self,
        doc_id: str,
        *,
        inline_token_limit: int = 6000,
    ) -> Dict[str, Any]:
        """长短文档双模上下文路由：短文档直通全文，长文档输出目录大纲与按需工具指引。"""
        doc = self.get(doc_id)
        if doc is None:
            return {"mode": "missing", "doc_id": doc_id, "approx_tokens": 0, "context": ""}

        if doc.approx_tokens <= inline_token_limit:
            return {
                "mode": "inline",
                "doc_id": doc.doc_id,
                "approx_tokens": doc.approx_tokens,
                "context": doc.raw_text,
            }

        outline_lines = [
            f"- [L{item.get('level', 4)} | 第{item.get('page_num', 1)}页] {item.get('title', '')}"
            for item in doc.structure.heading_outline[:40]
        ] or ["- （未检测到显式章节标题，请使用 search_document / read_document_pages 按页查阅）"]

        table_lines = [
            f"- 表{tbl.table_index} ({tbl.table_number}, 第{tbl.page_num}页): 列={', '.join(tbl.headers[:6])}"
            for tbl in doc.structure.tables[:20]
        ]

        head_preview = doc.raw_text[:500].strip()
        tail_preview = doc.raw_text[-400:].strip() if len(doc.raw_text) > 900 else ""
        sections = [
            f"【长文档渐进式工作区视图】文档《{doc.filename}》| doc_id={doc.doc_id} | 共 {doc.page_count} 页 | 约 {doc.approx_tokens} tokens",
            "### 1. 文档目录大纲\n" + "\n".join(outline_lines),
        ]
        if table_lines:
            sections.append("### 2. 结构化表格清单\n" + "\n".join(table_lines))
        sections.append(f"### 3. 文档开头摘要\n{head_preview}")
        if tail_preview:
            sections.append(f"### 4. 文档结尾摘要\n{tail_preview}")
        sections.append(
            "### 5. 按需深查工具提示\n"
            f"如需细查条款或表格，请调用 `search_document(doc_id='{doc.doc_id}', query=...)`、"
            f"`read_document_pages(doc_id='{doc.doc_id}', start_page=..., end_page=...)` 或 "
            f"`get_document_table(doc_id='{doc.doc_id}', table_index=...)`。"
        )
        return {
            "mode": "progressive",
            "doc_id": doc.doc_id,
            "approx_tokens": doc.approx_tokens,
            "context": "\n\n".join(sections),
        }


document_store = DocumentStore()
