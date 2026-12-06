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
    TimelineEvent,
    audit_cross_documents,
    audit_uploaded_files,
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
from domains.legal.documents.dossier_exporter import (
    CaseDossierRequest,
    build_case_dossier_docx,
)
from domains.legal.documents.ocr_engine import (
    OCRResult,
    extract_text_from_image_bytes,
    ocr_scanned_pdf_page,
)
from app.core.documents.pdf_structure_extractor import (
    DocumentStructureMetadata,
    DocumentTable,
    PageStructureMetadata,
    extract_text_structure_metadata,
)
from domains.legal.documents.pdf_structure_extractor import extract_pdf_structure_with_fitz
from domains.legal.documents.pleading_exporter import (
    PartyInfo,
    PleadingRequest,
    build_pleading_docx,
)
from domains.legal.documents.redline_exporter import (
    RedlineEdit,
    analyze_contract_redlines,
    build_redline_docx,
)

__all__ = [
    "CaseDossierRequest",
    "ContractClause",
    "CrossDocAuditResult",
    "CrossDocConflict",
    "CrossDocInput",
    "DocumentStructureMetadata",
    "DocumentTable",
    "ElementCoverageItem",
    "IMAGE_DOC_EXTENSIONS",
    "OCRResult",
    "PageStructureMetadata",
    "ParsedLegalDocument",
    "PartyInfo",
    "PleadingRequest",
    "SUPPORTED_DOC_EXTENSIONS",
    "TimelineEvent",
    "audit_cross_documents",
    "audit_uploaded_files",
    "build_case_dossier_docx",
    "build_pleading_docx",
    "classify_legal_document",
    "extract_document_with_metadata",
    "extract_legal_entities",
    "extract_pdf_structure_with_fitz",
    "extract_text_from_bytes",
    "extract_text_from_image_bytes",
    "extract_text_structure_metadata",
    "ocr_scanned_pdf_page",
    "parse_legal_text_document",
    "split_contract_clauses",
    "RedlineEdit",
    "analyze_contract_redlines",
    "build_redline_docx",
]
