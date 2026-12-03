"""
app/core/tool_engine/transaction_guard.py
=========================================
Declarative tool side-effect classification, idempotency deduplication, HITL
approval gate, non-silent degradation disclosure, and LIFO Saga compensation.
"""

from __future__ import annotations

import inspect
import time
from collections import OrderedDict
from dataclasses import dataclass
from enum import Enum
from typing import Any, Callable, Dict, List, Optional, Tuple

from loguru import logger
from pydantic import BaseModel, Field

_MISSING = object()


class ToolEffectLevel(str, Enum):
    """Side-effect classification governing idempotency and compensation rules."""

    READ_ONLY = "READ_ONLY"
    EPHEMERAL_STATE = "EPHEMERAL_STATE"
    PERSISTENT_WRITE = "PERSISTENT_WRITE"


class ToolErrorPolicy(str, Enum):
    """Failure handling policy applied when a guarded tool raises an error."""

    RETRY_BOUNDED = "RETRY_BOUNDED"
    DEGRADE_WITH_DISCLOSURE = "DEGRADE_WITH_DISCLOSURE"
    FAIL_CLOSED = "FAIL_CLOSED"
    COMPENSATE_AND_ABORT = "COMPENSATE_AND_ABORT"


class ToolExecutionSpec(BaseModel):
    """Declarative policy binding effect level, retry budget, HITL, and failure behavior."""

    tool_name: str
    effect_level: ToolEffectLevel = ToolEffectLevel.READ_ONLY
    error_policy: ToolErrorPolicy = ToolErrorPolicy.FAIL_CLOSED
    max_retries: int = Field(default=0, ge=0, le=3)
    requires_hitl: bool = False
    disclosure_label: str = ""


class DegradedStepRecord(BaseModel):
    """Explicit non-silent record produced when an optional tool degrades."""

    tool_name: str
    reason: str
    disclosure: str


class CompensationRecord(BaseModel):
    """Execution outcome of a single LIFO compensation step."""

    name: str
    succeeded: bool
    error: Optional[str] = None


class HITLApprovalRequiredError(RuntimeError):
    """Raised when a PERSISTENT_WRITE tool requires human approval before execution."""

    def __init__(self, tool_name: str, reason: str, idempotency_key: Optional[str] = None):
        super().__init__(f"HITL approval required for '{tool_name}': {reason}")
        self.tool_name = tool_name
        self.reason = reason
        self.idempotency_key = idempotency_key


class IdempotencyLedger:
    """TTL- and capacity-bounded idempotency cache scoped by (tenant_id, user_id, key)."""

    def __init__(self, *, ttl_seconds: float = 3600.0, max_entries: int = 1024):
        self._ttl_seconds = max(1.0, float(ttl_seconds))
        self._max_entries = max(1, int(max_entries))
        self._store: OrderedDict[Tuple[str, str, str], Tuple[float, Any]] = OrderedDict()

    def _purge_expired(self, now: float) -> None:
        expired = [k for k, (exp, _) in self._store.items() if exp <= now]
        for k in expired:
            self._store.pop(k, None)

    def get(self, tenant_id: str, user_id: str, key: str, default: Any = None) -> Any:
        """Return cached result for (tenant_id, user_id, key) if present and unexpired."""
        now = time.monotonic()
        self._purge_expired(now)
        composite = (tenant_id, user_id, key)
        entry = self._store.get(composite)
        if entry is None:
            return default
        self._store.move_to_end(composite)
        return entry[1]

    def record(self, tenant_id: str, user_id: str, key: str, value: Any) -> None:
        """Store execution result with bounded LRU + TTL eviction."""
        now = time.monotonic()
        self._purge_expired(now)
        composite = (tenant_id, user_id, key)
        self._store[composite] = (now + self._ttl_seconds, value)
        self._store.move_to_end(composite)
        while len(self._store) > self._max_entries:
            self._store.popitem(last=False)

    def clear(self) -> None:
        """Clear all recorded idempotency entries."""
        self._store.clear()


@dataclass
class _CompensationEntry:
    name: str
    fn: Callable[[], Any]
    on_exit_always: bool = False


async def _invoke_maybe_async(fn: Callable[..., Any], *args: Any) -> Any:
    res = fn(*args)
    if inspect.isawaitable(res):
        return await res
    return res


class CompensationScope:
    """Async execution scope managing idempotency, explicit degradation, and LIFO Saga rollback."""

    def __init__(
        self,
        session_id: str = "default",
        *,
        tenant_id: str = "default",
        user_id: str = "default",
        idempotency_ledger: Optional[IdempotencyLedger] = None,
    ):
        self.session_id = session_id
        self.tenant_id = tenant_id
        self.user_id = user_id
        self._ledger = idempotency_ledger or IdempotencyLedger()
        self._stack: List[_CompensationEntry] = []
        self.degraded_steps: List[DegradedStepRecord] = []
        self.compensation_records: List[CompensationRecord] = []

    async def __aenter__(self) -> "CompensationScope":
        return self

    async def __aexit__(self, exc_type: Any, exc_val: Any, exc_tb: Any) -> bool:
        await self.rollback(only_always=(exc_type is None))
        return False

    def register_compensation(
        self,
        name: str,
        fn: Callable[[], Any],
        *,
        on_exit_always: bool = False,
    ) -> None:
        """Push a compensation callback onto the LIFO rollback stack."""
        self._stack.append(_CompensationEntry(name=name, fn=fn, on_exit_always=on_exit_always))

    def record_degradation(
        self,
        tool_name: str,
        reason: str,
        disclosure: Optional[str] = None,
    ) -> DegradedStepRecord:
        """Record an explicit non-silent degradation notice for downstream disclosure."""
        text = (disclosure or "").strip() or f"{tool_name} 执行降级（{reason}）"
        rec = DegradedStepRecord(tool_name=tool_name, reason=reason, disclosure=text)
        self.degraded_steps.append(rec)
        return rec

    def _validate_write_preconditions(
        self,
        spec: ToolExecutionSpec,
        idempotency_key: Optional[str],
        hitl_approved: bool,
    ) -> Tuple[bool, Any]:
        if spec.effect_level != ToolEffectLevel.PERSISTENT_WRITE:
            return False, None
        if not idempotency_key or not idempotency_key.strip():
            raise ValueError(f"Tool '{spec.tool_name}' with PERSISTENT_WRITE requires idempotency_key")
        cached = self._ledger.get(self.tenant_id, self.user_id, idempotency_key, default=_MISSING)
        if cached is not _MISSING:
            return True, cached
        if spec.requires_hitl and not hitl_approved:
            raise HITLApprovalRequiredError(
                spec.tool_name,
                "持久写操作必须先经过人工审批确认",
                idempotency_key=idempotency_key,
            )
        return False, None

    async def execute_guarded(
        self,
        spec: ToolExecutionSpec,
        fn: Callable[[], Any],
        *,
        idempotency_key: Optional[str] = None,
        hitl_approved: bool = False,
        compensate_fn: Optional[Callable[[Any], Any]] = None,
        fallback_value: Any = None,
    ) -> Any:
        """Execute a tool under its declared effect level, retry budget, HITL gate, and Saga hook."""
        hit_cache, cached_val = self._validate_write_preconditions(spec, idempotency_key, hitl_approved)
        if hit_cache:
            return cached_val

        max_attempts = 1 + (spec.max_retries if spec.error_policy == ToolErrorPolicy.RETRY_BOUNDED else 0)
        last_exc: Optional[Exception] = None
        for attempt in range(1, max_attempts + 1):
            try:
                result = await _invoke_maybe_async(fn)
                if compensate_fn is not None:
                    self.register_compensation(
                        f"{spec.tool_name}:compensate",
                        lambda r=result, cb=compensate_fn: cb(r),
                        on_exit_always=(spec.effect_level == ToolEffectLevel.EPHEMERAL_STATE),
                    )
                if spec.effect_level == ToolEffectLevel.PERSISTENT_WRITE and idempotency_key:
                    self._ledger.record(self.tenant_id, self.user_id, idempotency_key, result)
                return result
            except Exception as exc:
                last_exc = exc
                logger.warning(
                    f"[TransactionalToolGuard] tool={spec.tool_name} attempt={attempt}/{max_attempts} failed: {exc}"
                )

        assert last_exc is not None
        if spec.error_policy == ToolErrorPolicy.DEGRADE_WITH_DISCLOSURE:
            self.record_degradation(spec.tool_name, str(last_exc), disclosure=spec.disclosure_label or None)
            return fallback_value
        if spec.error_policy == ToolErrorPolicy.COMPENSATE_AND_ABORT:
            await self.rollback(only_always=False)
        raise last_exc

    async def rollback(self, *, only_always: bool = False) -> List[CompensationRecord]:
        """Run registered compensations in LIFO order, isolating individual failures."""
        executed: List[CompensationRecord] = []
        retained: List[_CompensationEntry] = []
        for entry in reversed(self._stack):
            if only_always and not entry.on_exit_always:
                retained.append(entry)
                continue
            try:
                await _invoke_maybe_async(entry.fn)
                rec = CompensationRecord(name=entry.name, succeeded=True)
            except Exception as exc:
                logger.warning(f"[TransactionalToolGuard] compensation '{entry.name}' failed: {exc}")
                rec = CompensationRecord(name=entry.name, succeeded=False, error=str(exc))
            executed.append(rec)
            self.compensation_records.append(rec)
        self._stack = list(reversed(retained))
        return executed


_default_idempotency_ledger = IdempotencyLedger()


def get_default_idempotency_ledger() -> IdempotencyLedger:
    """Return the process-wide shared idempotency ledger."""
    return _default_idempotency_ledger
