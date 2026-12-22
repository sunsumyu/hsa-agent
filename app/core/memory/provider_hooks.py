"""
app.core.memory.provider_hooks
==============================
Unified 4-hook lifecycle interface for MemoryHub (inspired by Hermes Memory Providers):
1. inject_context: session-frozen hot memory snapshot for dynamic prompt tail
2. prefetch: async recall hook for upcoming turns
3. sync_turn: non-blocking working-memory turn sync
4. on_session_end: safe low-confidence (`llm_inferred`) candidate consolidation
"""

from __future__ import annotations

from typing import Any, Dict, Iterable, List, Mapping, Optional
from loguru import logger

from app.core.memory.admission_guard import validate_memory_admission


def _resolve_hub(hub: Any = None) -> Any:
    if hub is not None:
        return hub
    from app.core.memory import memory_hub

    return memory_hub


def extract_session_user_ids(
    state: Optional[Mapping[str, Any]] = None,
    metadata: Optional[Mapping[str, Any]] = None,
) -> tuple[str, Optional[str]]:
    """Extract normalized (session_id, user_id) from metadata/state."""
    st = state or {}
    meta = metadata if metadata is not None else (st.get("metadata") or {})
    session_id = str(meta.get("session_id") or st.get("session_id") or "").strip()
    user_id = str(meta.get("user_id") or "").strip() or None
    return session_id, user_id


class MemoryLifecycleHooks:
    """Thin facade exposing the 4 lifecycle hooks over MemoryHub."""

    def __init__(self, hub: Any = None):
        self._hub = hub

    @property
    def hub(self) -> Any:
        return _resolve_hub(self._hub)

    def inject_context(
        self,
        session_id: str,
        user_id: Optional[str] = None,
        tenant_id: Optional[str] = None,
        *,
        turn_index: Optional[int] = None,
        supplement_provider: Optional[Any] = None,
        config: Optional[Any] = None,
    ) -> str:
        """Return session-frozen (or two-layer cadence) prompt memory block; degrades silently."""
        clean_session = str(session_id or "").strip()
        if not clean_session:
            return ""
        try:
            kwargs: Dict[str, Any] = {"session_id": clean_session, "user_id": user_id}
            if tenant_id is not None:
                kwargs["tenant_id"] = tenant_id
            if turn_index is not None and hasattr(self.hub, "get_layered_prompt_memory"):
                kwargs["turn_index"] = turn_index
                if supplement_provider is not None:
                    kwargs["supplement_provider"] = supplement_provider
                if config is not None:
                    kwargs["config"] = config
                return self.hub.get_layered_prompt_memory(**kwargs) or ""
            return self.hub.get_frozen_prompt_memory(**kwargs) or ""
        except Exception as exc:
            logger.debug(f"[MemoryHooks] inject_context skipped: {exc}")
            return ""

    async def prefetch(
        self,
        query: str,
        session_id: str = "",
        user_id: Optional[str] = None,
        limit: int = 5,
    ) -> List[Any]:
        """Async memory prefetch hook for upcoming turns."""
        clean_query = str(query or "").strip()
        if not clean_query:
            return []
        try:
            return await self.hub.query(clean_query, limit=limit, user_id=user_id)
        except Exception as exc:
            logger.debug(f"[MemoryHooks] prefetch skipped ({session_id}): {exc}")
            return []

    def sync_turn(
        self,
        session_id: str,
        user_msg: str,
        ai_msg: str,
        tenant_id: Optional[str] = None,
    ) -> bool:
        """Sync compact turn summary into working memory without blocking callers."""
        clean_session = str(session_id or "").strip()
        if not clean_session:
            return False
        summary = f"Q: {str(user_msg or '').strip()[:200]} | A: {str(ai_msg or '').strip()[:300]}"
        try:
            self.hub.store_working(f"turn:{clean_session}", summary, tenant_id=tenant_id)
            return True
        except Exception as exc:
            logger.debug(f"[MemoryHooks] sync_turn skipped: {exc}")
            return False

    async def on_session_end(
        self,
        session_id: str,
        candidates: Iterable[Mapping[str, Any]],
        user_id: Optional[str] = None,
        tenant_id: Optional[str] = None,
    ) -> int:
        """Persist extracted end-of-session candidates as low-confidence `llm_inferred` entries."""
        accepted = 0
        for cand in candidates or ():
            content = str(cand.get("content") or "").strip()
            if not content:
                continue
            category = str(cand.get("category") or "audit_convention").strip().lower()
            meta: Dict[str, Any] = {
                "category": category,
                "source": "llm_inferred",  # Force lower confidence than explicit user statements
                "session_id": str(session_id or "").strip(),
            }
            if user_id:
                meta["user_id"] = user_id
            if tenant_id:
                meta["tenant_id"] = tenant_id

            allowed, reason = validate_memory_admission(content, memory_type="semantic", metadata=meta)
            if not allowed:
                logger.debug(f"[MemoryHooks] on_session_end candidate blocked: {reason}")
                continue
            try:
                res = await self.hub.add_memory(content, memory_type="semantic", importance=0.6, **meta)
                if "拒绝" not in str(res) and "未添加重复项" not in str(res) and "CAPACITY_EXCEEDED" not in str(res):
                    accepted += 1
            except Exception as exc:
                logger.debug(f"[MemoryHooks] on_session_end add skipped: {exc}")
        return accepted


def resolve_frozen_memory_from_state(
    state: Optional[Mapping[str, Any]],
    metadata: Optional[Mapping[str, Any]] = None,
    hub: Any = None,
) -> str:
    """Resolve wrapped `<frozen_memory>` block from state/metadata, or empty string."""
    session_id, user_id = extract_session_user_ids(state=state, metadata=metadata)
    if not session_id:
        return ""
    snapshot = MemoryLifecycleHooks(hub=hub).inject_context(session_id=session_id, user_id=user_id)
    if not snapshot:
        return ""
    return f"<frozen_memory>\n{snapshot}\n</frozen_memory>"
