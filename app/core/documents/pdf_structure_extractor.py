"""
app/core/documents/pdf_structure_extractor.py
=============================================
通用文档物理版面结构与元信息提取深模块：
1. 页码、页眉、页脚识别与剥离保留；
2. 表格编号、表头、数据行抽取及跨页续表合并；
3. 脚注（Footnote）与图片说明（Caption）提取；
4. Markdown / 中文层级大纲（H1-H6、编/章/节/条）提取。
"""

from __future__ import annotations

import re
from collections import Counter
from typing import Any, Callable, Dict, List, Optional, Set, Tuple

from loguru import logger
from pydantic import BaseModel, Field

_PAGE_MARKER_RE = re.compile(r"^\[第(\d+)页\]$")
_FOOTER_PAGE_RE = re.compile(
    r"^(?:第\s*\d+\s*页(?:\s*/\s*共?\s*\d+\s*页?)?|\d+\s*/\s*\d+|-\s*\d+\s*-|\d{1,4}|Page\s+\d+(?:\s+of\s+\d+)?)$",
    re.IGNORECASE,
)
_FOOTNOTE_RE = re.compile(r"^(?:[①②③④⑤⑥⑦⑧⑨⑩]|注\s*\d*\s*[：:]|\[\d+\]\s+|\*\s+)")
_CAPTION_RE = re.compile(r"^(?:附?图\s*[一二三四五六七八九十0-9]+(?:[\.\-][0-9]+)?(?:\s*[：:.\-—\s]\s*[^\n]{0,60})?)$")
_TABLE_TITLE_RE = re.compile(
    r"^(?:附?表\s*[一二三四五六七八九十0-9]+(?:[\.\-][0-9]+)?[^\n]{0,60}|续表[^\n]{0,60})$"
)
_MD_HEADING_RE = re.compile(r"^(#{1,6})\s+(.+?)\s*$")
_LEGAL_HIERARCHY_PATTERNS: Tuple[Tuple[int, re.Pattern[str]], ...] = (
    (1, re.compile(r"^第[一二三四五六七八九十百0-9]+编[^\n]{0,40}$")),
    (2, re.compile(r"^第[一二三四五六七八九十百0-9]+章[^\n]{0,40}$")),
    (3, re.compile(r"^第[一二三四五六七八九十百0-9]+节[^\n]{0,40}$")),
    (4, re.compile(r"^第[一二三四五六七八九十百千0-9]+条(?:之[一二三四五六七八九十0-9]+)?[^\n]{0,40}$")),
)
_MD_TABLE_SEP_RE = re.compile(r"^\|?(?:\s*:?-+:?\s*\|)+\s*:?-+:?\s*\|?$")


class DocumentTable(BaseModel):
    """文档结构化表格模型（含编号、表头与跨页状态）。"""

    table_index: int
    table_number: str = ""
    headers: List[str] = Field(default_factory=list)
    rows: List[List[str]] = Field(default_factory=list)
    page_num: int = 1
    end_page: int = 1
    is_cross_page: bool = False


class PageStructureMetadata(BaseModel):
    """单页物理版面结构元信息。"""

    page_num: int
    headers: List[str] = Field(default_factory=list)
    footers: List[str] = Field(default_factory=list)
    footnotes: List[str] = Field(default_factory=list)
    captions: List[str] = Field(default_factory=list)


class DocumentStructureMetadata(BaseModel):
    """整份文档的结构化元信息汇总。"""

    pages: List[PageStructureMetadata] = Field(default_factory=list)
    tables: List[DocumentTable] = Field(default_factory=list)
    footnotes: List[str] = Field(default_factory=list)
    captions: List[str] = Field(default_factory=list)
    heading_outline: List[Dict[str, Any]] = Field(default_factory=list)


def _normalize_edge_text(text: str) -> str:
    """归一化页眉/页脚候选文本（折叠空白并将数字替换为占位符）。"""
    cleaned = re.sub(r"\s+", " ", (text or "").strip())
    return re.sub(r"\d+", "#", cleaned)


def _is_protected_heading(text: str) -> bool:
    """判断文本是否为不应被当作页眉/页脚剥离的正文标题。"""
    stripped = (text or "").strip()
    if _MD_HEADING_RE.match(stripped):
        return True
    return any(pattern.match(stripped) for _, pattern in _LEGAL_HIERARCHY_PATTERNS)


def _collect_repeating_edge_texts(doc: Any) -> Tuple[Set[str], Set[str]]:
    """第一遍扫描多页 PDF 的顶部/底部区域，识别跨页重复页眉和页脚。"""
    if len(doc) < 2:
        return set(), set()

    header_counts: Counter[str] = Counter()
    footer_counts: Counter[str] = Counter()

    for page in doc:
        page_h = max(float(page.rect.height), 1.0)
        page_headers: Set[str] = set()
        page_footers: Set[str] = set()
        for blk in page.get_text("blocks"):
            if len(blk) < 7 or blk[6] != 0:
                continue
            txt = (blk[4] or "").strip()
            if not txt or _is_protected_heading(txt):
                continue
            norm = _normalize_edge_text(txt)
            if blk[3] <= page_h * 0.12:
                page_headers.add(norm)
            elif blk[1] >= page_h * 0.88:
                page_footers.add(norm)
        header_counts.update(page_headers)
        footer_counts.update(page_footers)

    repeat_headers = {k for k, cnt in header_counts.items() if cnt >= 2}
    repeat_footers = {k for k, cnt in footer_counts.items() if cnt >= 2}
    return repeat_headers, repeat_footers


def _split_block_footnotes(text: str) -> Tuple[List[str], List[str]]:
    """从底部区域文本块中拆分出脚注行与普通正文行。"""
    body_lines: List[str] = []
    footnotes: List[str] = []
    in_footnote = False

    for raw_ln in (text or "").splitlines():
        ln = raw_ln.strip()
        if not ln:
            continue
        if _FOOTNOTE_RE.match(ln):
            footnotes.append(ln)
            in_footnote = True
        elif in_footnote and len(ln) <= 80:
            footnotes[-1] = f"{footnotes[-1]} {ln}"
        else:
            body_lines.append(ln)
            in_footnote = False
    return body_lines, footnotes


def _find_table_title_above(
    blocks: List[Tuple[Any, ...]],
    table_bbox: Tuple[float, float, float, float],
) -> Tuple[str, bool]:
    """在表格上方 70pt 范围内检索表编号/表标题，返回 (标题, 是否显式匹配)。"""
    tx0, ty0, tx1, _ = table_bbox
    candidates: List[Tuple[float, str]] = []
    for blk in blocks:
        if len(blk) < 7 or blk[6] != 0:
            continue
        bx0, by0, bx1, by1, txt = blk[0], blk[1], blk[2], blk[3], (blk[4] or "").strip()
        if not txt or by1 > ty0 + 4.0 or (ty0 - by1) > 70.0:
            continue
        if bx1 < tx0 - 40.0 or bx0 > tx1 + 40.0:
            continue
        first_line = re.sub(r"\s+", " ", txt.splitlines()[0].strip())
        if _TABLE_TITLE_RE.match(first_line):
            candidates.append((ty0 - by1, first_line))
    if not candidates:
        return "", False
    candidates.sort(key=lambda item: item[0])
    return candidates[0][1], True


def _clean_table_matrix(raw_rows: List[List[Any]]) -> List[List[str]]:
    """清洗表格二维数组，去除空行并规范化单元格空白。"""
    cleaned: List[List[str]] = []
    for row in raw_rows or []:
        norm_row = [re.sub(r"\s+", " ", str(cell or "")).strip() for cell in row]
        if any(norm_row):
            cleaned.append(norm_row)
    return cleaned


def _extract_page_tables(
    page: Any,
    page_num: int,
    blocks: List[Tuple[Any, ...]],
    tables: List[DocumentTable],
    last_table_meta: Optional[Dict[str, Any]],
) -> Optional[Dict[str, Any]]:
    """提取单页表格并处理跨页续表合并，返回本页末张表的几何信息。"""
    try:
        finder = page.find_tables()
        found_tables = list(getattr(finder, "tables", None) or [])
    except Exception as exc:
        logger.debug(f"[PDFStructure] find_tables skipped on page {page_num}: {exc}")
        return last_table_meta

    page_h = max(float(page.rect.height), 1.0)
    current_last_meta = last_table_meta

    for tb in found_tables:
        matrix = _clean_table_matrix(tb.extract())
        if not matrix:
            continue
        headers = matrix[0]
        rows = matrix[1:]
        bbox = tuple(float(v) for v in tb.bbox)
        matched_title, has_explicit_title = _find_table_title_above(blocks, bbox)
        is_cont_title = "续表" in matched_title

        can_merge = (
            current_last_meta is not None
            and tables
            and current_last_meta["end_page"] == page_num - 1
            and current_last_meta["near_bottom"]
            and bbox[1] <= page_h * 0.25
            and len(headers) == len(tables[-1].headers) > 0
            and (headers == tables[-1].headers or is_cont_title or not has_explicit_title)
        )

        if can_merge:
            prev_tb = tables[-1]
            prev_tb.end_page = page_num
            prev_tb.is_cross_page = True
            if headers != prev_tb.headers:
                prev_tb.rows.append(headers)
            prev_tb.rows.extend(rows)
        else:
            next_idx = len(tables) + 1
            tables.append(
                DocumentTable(
                    table_index=next_idx,
                    table_number=matched_title or f"表{next_idx}",
                    headers=headers,
                    rows=rows,
                    page_num=page_num,
                    end_page=page_num,
                    is_cross_page=False,
                )
            )

        current_last_meta = {
            "end_page": page_num,
            "near_bottom": bbox[3] >= page_h * 0.68,
        }

    return current_last_meta


def _extract_single_page_blocks(
    page: Any,
    page_num: int,
    repeat_headers: Set[str],
    repeat_footers: Set[str],
) -> Tuple[str, PageStructureMetadata]:
    """剥离单页页眉/页脚/脚注，提取图注并按阅读顺序拼接正文。"""
    page_h = max(float(page.rect.height), 1.0)
    raw_blocks = [b for b in page.get_text("blocks") if len(b) >= 7 and b[6] == 0]
    raw_blocks.sort(key=lambda b: (round(float(b[1]), 1), round(float(b[0]), 1)))

    page_meta = PageStructureMetadata(page_num=page_num)
    body_parts: List[str] = []

    for blk in raw_blocks:
        y0, y1, raw_txt = float(blk[1]), float(blk[3]), (blk[4] or "").strip()
        if not raw_txt:
            continue
        one_line = re.sub(r"\s+", " ", raw_txt)
        norm = _normalize_edge_text(raw_txt)
        protected = _is_protected_heading(one_line)

        if y1 <= page_h * 0.12 and not protected and norm in repeat_headers:
            if one_line not in page_meta.headers:
                page_meta.headers.append(one_line)
            continue

        if y0 >= page_h * 0.88 and not protected and (_FOOTER_PAGE_RE.match(one_line) or norm in repeat_footers):
            if one_line not in page_meta.footers:
                page_meta.footers.append(one_line)
            continue

        if y0 >= page_h * 0.75:
            kept_lines, found_notes = _split_block_footnotes(raw_txt)
            page_meta.footnotes.extend(n for n in found_notes if n not in page_meta.footnotes)
            if not kept_lines:
                continue
            raw_txt = "\n".join(kept_lines)

        for ln in raw_txt.splitlines():
            clean_ln = re.sub(r"\s+", " ", ln.strip())
            if _CAPTION_RE.match(clean_ln) and clean_ln not in page_meta.captions:
                page_meta.captions.append(clean_ln)

        body_parts.append(raw_txt)

    return "\n".join(body_parts).strip(), page_meta


def extract_pdf_structure_with_fitz(
    doc: Any,
    *,
    enable_ocr: bool = True,
    ocr_fn: Optional[Callable[[Any], Any]] = None,
) -> Tuple[str, DocumentStructureMetadata, Dict[str, Any]]:
    """使用 PyMuPDF 提取 PDF 逐页正文、页眉页脚、表格、脚注、图注与大纲（支持按需注入 OCR 回调）。"""
    repeat_headers, repeat_footers = _collect_repeating_edge_texts(doc)
    pages_text: List[str] = []
    page_metas: List[PageStructureMetadata] = []
    tables: List[DocumentTable] = []
    all_footnotes: List[str] = []
    all_captions: List[str] = []
    last_table_meta: Optional[Dict[str, Any]] = None

    ocr_scores: List[float] = []
    ocr_warnings: List[str] = []
    ocr_used = False

    for idx, page in enumerate(doc, 1):
        blocks = list(page.get_text("blocks"))
        page_txt, page_meta = _extract_single_page_blocks(page, idx, repeat_headers, repeat_footers)
        last_table_meta = _extract_page_tables(page, idx, blocks, tables, last_table_meta)

        if enable_ocr and ocr_fn is not None and len(re.sub(r"\s+", "", page_txt)) < 15:
            ocr_res = ocr_fn(page)
            if getattr(ocr_res, "text", ""):
                page_txt = ocr_res.text.strip()
                ocr_used = True
                ocr_scores.append(ocr_res.avg_confidence)
                if ocr_res.low_confidence_warning:
                    ocr_warnings.append(ocr_res.low_confidence_warning)
            elif getattr(ocr_res, "low_confidence_warning", None):
                ocr_warnings.append(ocr_res.low_confidence_warning)

        page_metas.append(page_meta)
        all_footnotes.extend(n for n in page_meta.footnotes if n not in all_footnotes)
        all_captions.extend(c for c in page_meta.captions if c not in all_captions)
        pages_text.append(f"[第{idx}页]\n{page_txt}")

    joined_text = "\n\n".join(pages_text).strip()
    outline = extract_text_structure_metadata(joined_text).heading_outline
    structure = DocumentStructureMetadata(
        pages=page_metas,
        tables=tables,
        footnotes=all_footnotes,
        captions=all_captions,
        heading_outline=outline,
    )
    ocr_meta = {
        "ocr_used": ocr_used,
        "ocr_confidence": round(sum(ocr_scores) / len(ocr_scores), 4) if ocr_scores else None,
        "ocr_warning": ocr_warnings[0] if ocr_warnings else None,
        "structure": structure,
    }
    return joined_text, structure, ocr_meta


def _parse_markdown_table_block(
    lines: List[str],
    start_idx: int,
    prev_non_empty: str,
    page_num: int,
    next_table_index: int,
) -> Tuple[Optional[DocumentTable], int]:
    """解析连续的 Markdown 管道表格块并返回 (DocumentTable, 结束行索引)。"""
    if start_idx + 1 >= len(lines):
        return None, start_idx
    if "|" not in lines[start_idx] or not _MD_TABLE_SEP_RE.match(lines[start_idx + 1].strip()):
        return None, start_idx

    def _split_row(line: str) -> List[str]:
        stripped = line.strip().strip("|")
        return [cell.strip() for cell in stripped.split("|")]

    headers = _split_row(lines[start_idx])
    rows: List[List[str]] = []
    idx = start_idx + 2
    while idx < len(lines) and "|" in lines[idx] and lines[idx].strip():
        rows.append(_split_row(lines[idx]))
        idx += 1

    table_title = prev_non_empty if _TABLE_TITLE_RE.match(prev_non_empty) else f"表{next_table_index}"
    table = DocumentTable(
        table_index=next_table_index,
        table_number=table_title,
        headers=headers,
        rows=rows,
        page_num=page_num,
        end_page=page_num,
        is_cross_page=False,
    )
    return table, idx


def extract_text_structure_metadata(text: str) -> DocumentStructureMetadata:
    """从纯文本或 Markdown 中提取标题大纲、管道表格、脚注与图注。"""
    if not (text or "").strip():
        return DocumentStructureMetadata()

    lines = text.splitlines()
    current_page = 1
    heading_outline: List[Dict[str, Any]] = []
    footnotes: List[str] = []
    captions: List[str] = []
    tables: List[DocumentTable] = []
    prev_non_empty = ""

    idx = 0
    while idx < len(lines):
        line = lines[idx].strip()
        if not line:
            idx += 1
            continue

        page_m = _PAGE_MARKER_RE.match(line)
        if page_m:
            current_page = int(page_m.group(1))
            idx += 1
            continue

        parsed_table, next_idx = _parse_markdown_table_block(
            lines, idx, prev_non_empty, current_page, len(tables) + 1
        )
        if parsed_table is not None:
            tables.append(parsed_table)
            prev_non_empty = ""
            idx = next_idx
            continue

        md_m = _MD_HEADING_RE.match(line)
        if md_m:
            heading_outline.append(
                {"level": len(md_m.group(1)), "title": md_m.group(2).strip(), "page_num": current_page}
            )
        else:
            for level, pattern in _LEGAL_HIERARCHY_PATTERNS:
                if pattern.match(line):
                    heading_outline.append({"level": level, "title": line, "page_num": current_page})
                    break

        if _FOOTNOTE_RE.match(line) and line not in footnotes:
            footnotes.append(line)
        if _CAPTION_RE.match(line) and line not in captions:
            captions.append(line)

        prev_non_empty = line
        idx += 1

    return DocumentStructureMetadata(
        tables=tables,
        footnotes=footnotes,
        captions=captions,
        heading_outline=heading_outline,
    )
