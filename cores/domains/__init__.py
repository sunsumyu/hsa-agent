"""cores.domains — Pluggable domain extension contract, protocols, and registry."""

from cores.domains.protocols import (
    GraphStateOrchestratorProtocol,
    NoteStoreProtocol,
    ReportSynthesizerProtocol,
    RuleEngineProtocol,
    SQLSecurityGatewayProtocol,
    resolve_typed_service,
)
from cores.domains.registry import DomainEgressSpec, DomainPlugin, DomainRegistry

__all__ = [
    "DomainEgressSpec",
    "DomainPlugin",
    "DomainRegistry",
    "GraphStateOrchestratorProtocol",
    "NoteStoreProtocol",
    "ReportSynthesizerProtocol",
    "RuleEngineProtocol",
    "SQLSecurityGatewayProtocol",
    "resolve_typed_service",
]
