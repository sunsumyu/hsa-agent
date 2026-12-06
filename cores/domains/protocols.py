"""
cores/domains/protocols.py
==========================
Typed Protocol contracts for optional domain capabilities resolved by the generic base.
Replaces fine-grained string-keyed function lookups with cohesive, statically-typed facades.
"""

from __future__ import annotations

from typing import Any, Awaitable, Callable, Dict, List, Optional, Protocol, Tuple, Type, TypeVar, runtime_checkable

T = TypeVar("T")


@runtime_checkable
class SQLSecurityGatewayProtocol(Protocol):
    """Cohesive neuro-symbolic SQL validation, AST auditing, and dialect healing facade."""

    def clean_and_check_injection(self, sql: str) -> str: ...
    def parse_ast(self, sql: str) -> Any: ...
    def audit_contradiction(self, sql: str) -> None: ...
    def audit_table_whitelist(self, expression: Any) -> None: ...
    def audit_expected_table(self, expression: Any, expected_table: Optional[str] = None) -> None: ...
    def audit_disallowed_nodes(self, expression: Any) -> None: ...
    def extract_tables(self, expression: Any) -> List[str]: ...
    def align_table_case(self, expression: Any) -> None: ...
    def inject_tenant_isolation(self, expression: Any, tenant_id: Optional[str]) -> Any: ...
    def validate_columns(self, expression: Any) -> None: ...
    def suggest_field(self, hallucinated: str) -> str: ...
    def audit_complexity(self, expression: Any) -> None: ...
    def heal_dialect(self, sql: str) -> str: ...
    def heal_expression(self, expression: Any) -> Any: ...
    async def execute_with_auto_heal(
        self, query_fn: Callable[[str], Awaitable[List[Dict[str, Any]]]], sql: str
    ) -> Tuple[List[Dict[str, Any]], str]: ...


@runtime_checkable
class NoteStoreProtocol(Protocol):
    """External persistent note repository."""

    def read_relevant_notes(self, query: str, limit: int = 3) -> List[str]: ...
    def read_raw_text(self) -> str: ...
    def append_entry(self, entry: str, file_path: Optional[str] = None) -> None: ...


@runtime_checkable
class GraphStateOrchestratorProtocol(Protocol):
    """Graph checkpointer timeline, intervention, and fork orchestrator."""

    async def get_timeline_events(self, session_id: str, checkpointer: Optional[Any] = None) -> List[Dict[str, Any]]: ...
    async def intervene_findings(
        self, session_id: str, findings: Any, checkpointer: Optional[Any] = None
    ) -> Dict[str, Any]: ...
    async def fork_session(
        self, source_session: str, target_session: str, checkpointer: Optional[Any] = None
    ) -> Dict[str, Any]: ...


@runtime_checkable
class ReportSynthesizerProtocol(Protocol):
    """Domain workpaper/report synthesis facade."""

    def synthesize_workpaper(self, state: Dict[str, Any]) -> str: ...


@runtime_checkable
class RuleEngineProtocol(Protocol):
    """Deterministic domain rule execution facade."""

    async def execute_rule(self, rule_id: str, extra_filters: Dict[str, Any]) -> Any: ...


def resolve_typed_service(name: str, protocol: Type[T]) -> Optional[T]:
    """Resolve an optional domain service from ServiceProvider with runtime Protocol check."""
    from app.core.container import ServiceProvider

    instance = ServiceProvider.try_resolve(name)
    if instance is None:
        from cores.domains.registry import DomainRegistry

        DomainRegistry.register_all_services()
        instance = ServiceProvider.try_resolve(name)
    if instance is None:
        return None
    if not isinstance(instance, protocol):
        raise TypeError(f"Service '{name}' ({type(instance).__name__}) does not satisfy {protocol.__name__}")
    return instance
