"""
domains/legal/documents/__init__.py
===================================
法律文档解析与 Word Redline 修订导出深模块。
"""

from domains.legal.documents.cross_doc_auditor import (
    CrossDocAuditResult,
    CrossDocConflict,
    CrossDocInput,
    ElementCoverageItem,
    audit_cross_documents,
)
from domains.legal.documents.document_parser import (
    IMAGE_DOC_EXTENSIONS,
    SUPPORTED_DOC_EXTENSIONS,
    ContractClause,
    ParsedLegalDocument,
    classify_legal_document,
    extract_document_with_metadata,
    extract_legal_entities,
    extract_text_from_bytes,
    parse_legal_text_document,
    split_contract_clauses,
)
from domains.legal.documents.ocr_engine import (
    OCRResult,
    extract_text_from_image_bytes,
    ocr_scanned_pdf_page,
)
from domains.legal.documents.redline_exporter import (
    RedlineEdit,
    analyze_contract_redlines,
    build_redline_docx,
)

__all__ = [
    "ContractClause",
    "CrossDocAuditResult",
    "CrossDocConflict",
    "CrossDocInput",
    "ElementCoverageItem",
    "IMAGE_DOC_EXTENSIONS",
    "OCRResult",
    "ParsedLegalDocument",
    "SUPPORTED_DOC_EXTENSIONS",
    "audit_cross_documents",
    "classify_legal_document",
    "extract_document_with_metadata",
    "extract_legal_entities",
    "extract_text_from_bytes",
    "extract_text_from_image_bytes",
    "ocr_scanned_pdf_page",
    "parse_legal_text_document",
    "split_contract_clauses",
    "RedlineEdit",
    "analyze_contract_redlines",
    "build_redline_docx",
]
