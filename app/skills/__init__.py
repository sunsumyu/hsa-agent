"""
app/skills
==========
Generic Agent Skills Package (Security & Protocol Guards).

Domain-specific skills (HSA SQL/Schema/Rules/Federated) reside in ``domains/hsa/skills``.
"""

from app.skills import security

__all__ = ["security"]
