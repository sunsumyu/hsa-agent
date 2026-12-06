"""
app/core/documents/__init__.py
==============================
通用文档版面结构提取、工作空间存储与按需阅读工具底座。
"""

from app.core.documents.document_store import DocumentStore, StoredDocument, document_store
from app.core.documents.document_tools import (
    get_document_table,
    read_document_pages,
    search_document,
)
from app.core.documents.pdf_structure_extractor import (
    DocumentStructureMetadata,
    DocumentTable,
    PageStructureMetadata,
    extract_pdf_structure_with_fitz,
    extract_text_structure_metadata,
)

__all__ = [
    "DocumentStore",
    "DocumentStructureMetadata",
    "DocumentTable",
    "PageStructureMetadata",
    "StoredDocument",
    "document_store",
    "extract_pdf_structure_with_fitz",
    "extract_text_structure_metadata",
    "get_document_table",
    "read_document_pages",
    "search_document",
]
