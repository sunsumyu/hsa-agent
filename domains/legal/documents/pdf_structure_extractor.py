"""
domains/legal/documents/pdf_structure_extractor.py
================================================
向后兼容导出层：核心实现已上提至 `app.core.documents.pdf_structure_extractor`。
"""

from __future__ import annotations

from typing import Any, Callable, Dict, Optional, Tuple

from app.core.documents.pdf_structure_extractor import (
    DocumentStructureMetadata,
    DocumentTable,
    PageStructureMetadata,
    extract_pdf_structure_with_fitz as _core_extract_pdf_structure_with_fitz,
    extract_text_structure_metadata,
)


def extract_pdf_structure_with_fitz(
    doc: Any,
    *,
    enable_ocr: bool = True,
    ocr_fn: Optional[Callable[[Any], Any]] = None,
) -> Tuple[str, DocumentStructureMetadata, Dict[str, Any]]:
    """兼容旧路径的 PDF 结构化提取入口，默认注入法律领域离线 OCR 回调。"""
    resolved_ocr = ocr_fn
    if enable_ocr and resolved_ocr is None:
        from domains.legal.documents.ocr_engine import ocr_scanned_pdf_page

        resolved_ocr = ocr_scanned_pdf_page
    return _core_extract_pdf_structure_with_fitz(doc, enable_ocr=enable_ocr, ocr_fn=resolved_ocr)


__all__ = [
    "DocumentStructureMetadata",
    "DocumentTable",
    "PageStructureMetadata",
    "extract_pdf_structure_with_fitz",
    "extract_text_structure_metadata",
]
