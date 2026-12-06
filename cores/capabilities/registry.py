"""
cores/capabilities/registry.py
==============================
Contract and thread-safe runtime registry for mounting, unmounting, modifying,
and snapshotting hot-pluggable Agent Capabilities (e.g. L1 Rule Fast Track,
L2 Small Model Classifier, L3 LLM Fallback, Guardrails, RAG, Cache).

Every lifecycle mutation emits a CapabilityChangeEvent and optionally
notifies registered trajectory listeners.
"""

from __future__ import annotations

import threading
import uuid
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from typing import Any, Callable, Dict, List, Optional

from loguru import logger


@dataclass(frozen=True)
class CapabilityMetadata:
    """Immutable descriptor for a pluggable capability."""

    capability_id: str
    name: str
    layer: str = "GENERIC"  # e.g. L1_RULE, L2_SLM, L3_LLM, GUARDRAIL, TOOL
    version: str = "1.0.0"
    priority: int = 100
    description: str = ""
    config_hash: str = "default"
    tags: tuple[str, ...] = ()


class CapabilityPlugin:
    """Base class for any mountable/unmountable agent capability."""

    metadata: CapabilityMetadata

    def on_mount(self) -> None:
        """Hook invoked when capability is mounted into the active agent."""

    def on_unmount(self) -> None:
        """Hook invoked when capability is unmounted from the active agent."""

    async def execute(self, payload: Dict[str, Any]) -> Dict[str, Any]:
        """Run this capability on a single input payload."""
        raise NotImplementedError(f"Capability '{self.metadata.capability_id}' does not implement execute()")

    async def evaluate_isolated(self, cases: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
        """Evaluate this capability standalone on a list of test cases.

        Each case dict may contain ``case_id``, ``question``/``input``, and
        optional ``expected_intent`` or ``expected_output``.
        """
        results: List[Dict[str, Any]] = []
        for idx, case in enumerate(cases):
            cid = str(case.get("case_id") or f"cap-case-{idx + 1}")
            out = await self.execute(case)
            expected = case.get("expected_intent") or case.get("expected_output")
            actual = out.get("intent") or out.get("output")
            matched = bool(out.get("handled", False)) if expected is None else (actual == expected)
            results.append(
                {
                    "case_id": cid,
                    "question": str(case.get("question") or case.get("input") or ""),
                    "passed": matched,
                    "handled": bool(out.get("handled", False)),
                    "actual": actual,
                    "expected": expected,
                    "latency_ms": float(out.get("latency_ms", 0.0)),
                    "total_tokens": int(out.get("total_tokens", 0)),
                    "cost_usd": float(out.get("cost_usd", 0.0)),
                    "layer": self.metadata.layer,
                }
            )
        return results


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


@dataclass(frozen=True)
class CapabilityChangeEvent:
    """Recorded lifecycle mutation (MOUNT / UNMOUNT / MODIFY)."""

    event_id: str
    timestamp: str
    capability_id: str
    action: str  # "MOUNT" | "UNMOUNT" | "MODIFY"
    version: str
    config_hash: str
    reason: str
    enabled_snapshot: List[str] = field(default_factory=list)

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class CapabilitySnapshot:
    """Point-in-time fingerprint of all mounted capabilities."""

    enabled_ids: List[str]
    versions: Dict[str, str]
    hashes: Dict[str, str]

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


class CapabilityRegistry:
    """Central registry for hot-pluggable agent capabilities."""

    _lock = threading.RLock()
    _plugins: Dict[str, CapabilityPlugin] = {}
    _mounted: set[str] = set()
    _listeners: List[Callable[[CapabilityChangeEvent], None]] = []

    @classmethod
    def reset(cls) -> None:
        with cls._lock:
            cls._plugins.clear()
            cls._mounted.clear()
            cls._listeners.clear()

    @classmethod
    def add_change_listener(cls, listener: Callable[[CapabilityChangeEvent], None]) -> None:
        with cls._lock:
            if listener not in cls._listeners:
                cls._listeners.append(listener)

    @classmethod
    def register(cls, plugin: CapabilityPlugin, *, mount: bool = True, reason: str = "initial register") -> None:
        cid = plugin.metadata.capability_id
        if not cid:
            raise ValueError("CapabilityMetadata.capability_id must be non-empty")
        with cls._lock:
            cls._plugins[cid] = plugin
            if mount:
                cls._mounted.add(cid)
                plugin.on_mount()
                cls._emit_event(cid, "MOUNT", plugin.metadata, reason)

    @classmethod
    def mount(cls, capability_id: str, *, reason: str = "manual mount") -> CapabilityChangeEvent:
        with cls._lock:
            plugin = cls._plugins.get(capability_id)
            if plugin is None:
                raise KeyError(f"Unknown capability '{capability_id}'")
            cls._mounted.add(capability_id)
            plugin.on_mount()
            return cls._emit_event(capability_id, "MOUNT", plugin.metadata, reason)

    @classmethod
    def unmount(cls, capability_id: str, *, reason: str = "manual unmount") -> CapabilityChangeEvent:
        with cls._lock:
            plugin = cls._plugins.get(capability_id)
            if plugin is None:
                raise KeyError(f"Unknown capability '{capability_id}'")
            cls._mounted.discard(capability_id)
            plugin.on_unmount()
            return cls._emit_event(capability_id, "UNMOUNT", plugin.metadata, reason)

    @classmethod
    def modify(
        cls,
        capability_id: str,
        *,
        version: Optional[str] = None,
        config_hash: Optional[str] = None,
        reason: str = "capability modified",
    ) -> CapabilityChangeEvent:
        with cls._lock:
            plugin = cls._plugins.get(capability_id)
            if plugin is None:
                raise KeyError(f"Unknown capability '{capability_id}'")
            old = plugin.metadata
            plugin.metadata = CapabilityMetadata(
                capability_id=old.capability_id,
                name=old.name,
                layer=old.layer,
                version=version or old.version,
                priority=old.priority,
                description=old.description,
                config_hash=config_hash or old.config_hash,
                tags=old.tags,
            )
            return cls._emit_event(capability_id, "MODIFY", plugin.metadata, reason)

    @classmethod
    def is_mounted(cls, capability_id: str) -> bool:
        with cls._lock:
            return capability_id in cls._mounted

    @classmethod
    def get(cls, capability_id: str) -> Optional[CapabilityPlugin]:
        with cls._lock:
            return cls._plugins.get(capability_id)

    @classmethod
    def list_mounted_plugins(cls, *, tag: Optional[str] = None) -> List[CapabilityPlugin]:
        """Return mounted capability plugins sorted by ascending priority."""
        with cls._lock:
            plugins = [
                cls._plugins[cid]
                for cid in cls._mounted
                if cid in cls._plugins and (tag is None or tag in cls._plugins[cid].metadata.tags)
            ]
        return sorted(plugins, key=lambda p: (p.metadata.priority, p.metadata.capability_id))

    @classmethod
    def list_capabilities(cls) -> List[Dict[str, Any]]:
        with cls._lock:
            items: List[Dict[str, Any]] = []
            for cid, plugin in sorted(cls._plugins.items()):
                meta = plugin.metadata
                items.append(
                    {
                        "capability_id": meta.capability_id,
                        "name": meta.name,
                        "layer": meta.layer,
                        "version": meta.version,
                        "config_hash": meta.config_hash,
                        "description": meta.description,
                        "mounted": cid in cls._mounted,
                        "tags": list(meta.tags),
                    }
                )
            return items

    @classmethod
    def snapshot(cls) -> CapabilitySnapshot:
        with cls._lock:
            enabled = sorted(cls._mounted)
            return CapabilitySnapshot(
                enabled_ids=enabled,
                versions={cid: cls._plugins[cid].metadata.version for cid in enabled if cid in cls._plugins},
                hashes={cid: cls._plugins[cid].metadata.config_hash for cid in enabled if cid in cls._plugins},
            )

    @classmethod
    def _emit_event(
        cls,
        capability_id: str,
        action: str,
        meta: CapabilityMetadata,
        reason: str,
    ) -> CapabilityChangeEvent:
        event = CapabilityChangeEvent(
            event_id=f"cap-evt-{uuid.uuid4().hex[:10]}",
            timestamp=_utc_now_iso(),
            capability_id=capability_id,
            action=action,
            version=meta.version,
            config_hash=meta.config_hash,
            reason=reason,
            enabled_snapshot=sorted(cls._mounted),
        )
        for listener in list(cls._listeners):
            try:
                listener(event)
            except Exception as exc:
                logger.warning(f"[CapabilityRegistry] listener failed: {exc}")
        return event
