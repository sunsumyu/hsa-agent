"""
domains/legal/security/__init__.py
==================================
法律智能体数据安全与伦理墙模块：可逆 PII 脱敏网关、API 令牌鉴权与案件级隔离。
"""

from domains.legal.security.audit_trail import (
    ChainVerificationResult,
    LegalAuditEntry,
    LegalAuditTrail,
    legal_audit_trail,
)
from domains.legal.security.case_isolation import (
    LegalAuthError,
    LegalEthicalWallError,
    build_scoped_thread_id,
    verify_case_access,
    verify_legal_api_auth,
)
from domains.legal.security.pii_guard import LegalPIIGuard, legal_pii_guard

__all__ = [
    "ChainVerificationResult",
    "LegalAuditEntry",
    "LegalAuditTrail",
    "LegalAuthError",
    "LegalEthicalWallError",
    "LegalPIIGuard",
    "build_scoped_thread_id",
    "legal_audit_trail",
    "legal_pii_guard",
    "verify_case_access",
    "verify_legal_api_auth",
]
