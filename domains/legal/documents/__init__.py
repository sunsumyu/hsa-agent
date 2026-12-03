"""
domains/legal/documents/__init__.py
===================================
法律文档解析与 Word Redline 修订导出深模块。
"""

from domains.legal.documents.document_parser import (
    ContractClause,
    ParsedLegalDocument,
    classify_legal_document,
    extract_legal_entities,
    extract_text_from_bytes,
    parse_legal_text_document,
    split_contract_clauses,
)
from domains.legal.documents.redline_exporter import (
    RedlineEdit,
    analyze_contract_redlines,
    build_redline_docx,
)

__all__ = [
    "ContractClause",
    "ParsedLegalDocument",
    "classify_legal_document",
    "extract_legal_entities",
    "extract_text_from_bytes",
    "parse_legal_text_document",
    "split_contract_clauses",
    "RedlineEdit",
    "analyze_contract_redlines",
    "build_redline_docx",
]
