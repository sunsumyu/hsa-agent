"""
app/core/rag/citation_store.py
==============================
引文溯源台账持久化存储（内存 LRU + JSON 落盘）：
按 citation_id 保存完整 CitationRecord（含原文摘录 snippet、页码、章节与内容哈希），
供前端点击引文角标时按需拉取原文档片段或页上下文。
"""

from __future__ import annotations

import json
import os
import re
import threading
from collections import OrderedDict
from pathlib import Path
from typing import Any, Dict, List, Optional
from urllib.parse import quote

from loguru import logger

_DEFAULT_STORE_PATH = Path("data/citations_ledger.json")
_DEFAULT_KB_FILES_DIR = Path("data/knowledge_base/files")
_DEFAULT_PAGE_INDEX_PATH = Path("data/knowledge_base/page_index.json")
_MAX_CACHED_CITATIONS = 2000
_TITLE_SUFFIX_RE = re.compile(r"(?:_20\d{2}|_NPC)$", re.IGNORECASE)
_ARTICLE_NUM_RE = re.compile(r"第[一二三四五六七八九十百零\d]+条")
_PAGE_INDEX_CACHE: Optional[Dict[str, Any]] = None


def _load_page_index() -> Dict[str, Any]:
    """懒加载 PDF 条文->页码索引（若不存在则返回空字典）。"""
    global _PAGE_INDEX_CACHE
    if _PAGE_INDEX_CACHE is not None:
        return _PAGE_INDEX_CACHE
    if not _DEFAULT_PAGE_INDEX_PATH.is_file():
        return {}
    try:
        data = json.loads(_DEFAULT_PAGE_INDEX_PATH.read_text(encoding="utf-8"))
        if isinstance(data, dict):
            _PAGE_INDEX_CACHE = data
            return data
    except Exception as exc:
        logger.debug(f"[CitationStore] Failed to load page_index.json: {exc}")
    return {}


def resolve_pdf_page_number(
    filename: str,
    article_num: str = "",
    section_path: str = "",
) -> Optional[int]:
    """根据条文号/章节定位知识库 PDF 的真实物理页码（找不到返回 None，不猜页码）。"""
    if not filename:
        return None
    index = _load_page_index()
    entry = index.get(filename)
    if not isinstance(entry, dict):
        return None
    articles = entry.get("articles") or {}
    if not isinstance(articles, dict) or not articles:
        return None

    for raw in (article_num, section_path):
        text = str(raw or "").replace(" ", "").strip()
        if not text:
            continue
        if text in articles:
            return int(articles[text])
        match = _ARTICLE_NUM_RE.search(text)
        if match and match.group(0) in articles:
            return int(articles[match.group(0)])
    return None


def get_knowledge_base_files_dir() -> Path:
    """返回知识库原始文档目录。"""
    env_dir = os.getenv("ARGUS_KB_FILES_DIR", "").strip()
    return Path(env_dir) if env_dir else _DEFAULT_KB_FILES_DIR


def _normalize_doc_key(name: str) -> str:
    """提取用于模糊匹配法规原文件的规范化名称。"""
    base = (name or "").strip().rsplit("/", 1)[-1].rsplit("\\", 1)[-1]
    stem = re.sub(r"\.(pdf|docx?|html?|md|txt)$", "", base, flags=re.IGNORECASE)
    stem = _TITLE_SUFFIX_RE.sub("", stem)
    return re.sub(r"[\s《》【】()（）_\-]+", "", stem).lower()


def resolve_knowledge_base_file(
    source_doc: str = "",
    law_title: str = "",
    kb_dir: Optional[Path] = None,
) -> Optional[str]:
    """将引文中的 source_doc 或 law_title 映射为知识库目录下的真实文件名。"""
    root = Path(kb_dir) if kb_dir else get_knowledge_base_files_dir()
    if not root.is_dir():
        return None

    files = sorted((p.name for p in root.iterdir() if p.is_file()), key=len, reverse=True)
    if not files:
        return None

    raw_base = (source_doc or "").strip().rsplit("/", 1)[-1].rsplit("\\", 1)[-1]
    if raw_base and raw_base in files:
        return raw_base

    candidates = [_normalize_doc_key(law_title), _normalize_doc_key(raw_base)]
    candidates = [c for c in candidates if len(c) >= 4]
    if not candidates:
        return None

    indexed = [(fname, _normalize_doc_key(fname)) for fname in files]
    for cand in candidates:
        for fname, fkey in indexed:
            if cand == fkey:
                return fname
    for cand in candidates:
        for fname, fkey in indexed:
            if cand in fkey or fkey in cand:
                return fname
    return None


def build_knowledge_base_file_url(filename: str, page_num: Optional[int] = None) -> str:
    """构造前端可直接点击预览的知识库文件 URL（PDF 支持 #page=N 定位）。"""
    url = f"/agent/knowledge-base/files/{quote(filename)}"
    if page_num and filename.lower().endswith(".pdf"):
        try:
            pno = int(page_num)
            if pno > 0:
                url = f"{url}#page={pno}"
        except (TypeError, ValueError) as exc:
            logger.debug(f"[CitationStore] Invalid page number skipped: {exc}")
    return url


class CitationStore:
    """线程安全的引文溯源台账持久化存储。"""

    def __init__(self, store_path: Optional[Path] = None, max_items: int = _MAX_CACHED_CITATIONS):
        self.store_path = Path(store_path) if store_path else _DEFAULT_STORE_PATH
        self.max_items = max(100, int(max_items))
        self._lock = threading.Lock()
        self._records: OrderedDict[str, Dict[str, Any]] = OrderedDict()
        self._load_from_disk()

    def _load_from_disk(self) -> None:
        if not self.store_path.exists():
            return
        try:
            raw = json.loads(self.store_path.read_text(encoding="utf-8"))
            items = raw if isinstance(raw, list) else raw.get("items", [])
            for rec in items:
                if isinstance(rec, dict) and rec.get("citation_id"):
                    self._records[str(rec["citation_id"])] = dict(rec)
        except Exception as exc:
            logger.debug(f"[CitationStore] Load skipped: {exc}")

    def _flush_to_disk(self) -> None:
        try:
            self.store_path.parent.mkdir(parents=True, exist_ok=True)
            payload = list(self._records.values())[-self.max_items :]
            tmp_path = self.store_path.with_suffix(".tmp")
            tmp_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
            os.replace(tmp_path, self.store_path)
        except Exception as exc:
            logger.debug(f"[CitationStore] Persist skipped: {exc}")

    def save_many(self, records: List[Dict[str, Any]]) -> None:
        """批量写入引文记录并持久化到磁盘。"""
        valid = [dict(r) for r in (records or []) if isinstance(r, dict) and r.get("citation_id")]
        if not valid:
            return
        with self._lock:
            for rec in valid:
                cid = str(rec["citation_id"])
                if cid in self._records:
                    self._records.move_to_end(cid)
                self._records[cid] = rec
            while len(self._records) > self.max_items:
                self._records.popitem(last=False)
            self._flush_to_disk()

    def get(self, citation_id: str) -> Optional[Dict[str, Any]]:
        """按 citation_id 查询完整引文详情；若关联本地已登记文档且有页码，附带当页上下文。"""
        cid = (citation_id or "").strip()
        if not cid:
            return None
        with self._lock:
            rec = self._records.get(cid)
            if rec is None:
                return None
            self._records.move_to_end(cid)
            result = dict(rec)

        page_num = result.get("page_num")
        doc_id = result.get("doc_id")
        if doc_id and page_num:
            try:
                from app.core.documents import document_store

                page_res = document_store.read_pages(str(doc_id), int(page_num), int(page_num), max_pages=1)
                if page_res.get("found") and page_res.get("content"):
                    result["page_context"] = page_res["content"]
            except Exception as exc:
                logger.debug(f"[CitationStore] page_context lookup skipped: {exc}")

        matched_file = resolve_knowledge_base_file(
            source_doc=str(result.get("source_doc") or ""),
            law_title=str(result.get("law_title") or ""),
        )
        if matched_file:
            if not result.get("page_num"):
                resolved_page = resolve_pdf_page_number(
                    matched_file,
                    article_num=str(result.get("article_num") or ""),
                    section_path=str(result.get("section_path") or ""),
                )
                if resolved_page:
                    result["page_num"] = resolved_page
            result["source_file"] = matched_file
            result["file_url"] = build_knowledge_base_file_url(matched_file, result.get("page_num"))
        return result


citation_store = CitationStore()
