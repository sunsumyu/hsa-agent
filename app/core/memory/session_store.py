"""
app/core/memory/session_store.py
================================
Multi-tenant & multi-user conversation session metadata store delegating
persistence to pluggable SQLite/PostgreSQL backends with 3-stage title
management (T0 fallback, T1 async LLM refinement, T2 manual rename lock).
"""

from __future__ import annotations

import json
import uuid
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

from langchain_core.messages import AIMessage, HumanMessage
from loguru import logger

from app.core.container import LazyProxy
from app.core.context import tenant_context, user_context
from app.core.memory.conversation_organizer import (
    ConversationOrganizer,
    OrganizedSession,
    conversation_organizer,
    extract_turns,
)
from app.core.memory.pii_scrubber import pii_scrubber
from app.core.memory.session_backends import (
    SessionBackend,
    SQLiteSessionBackend,
    create_session_backend,
)
from app.core.memory.session_cleanup import (
    cluster_sessions,
    detect_is_test_session,
    execute_session_cleanup,
)
from app.core.memory.session_title_generator import (
    SessionTitleGenerator,
    build_fallback_title,
    is_substantive_message,
    sanitize_title,
    session_title_generator,
)


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _resolve_tenant(tenant_id: Optional[str]) -> str:
    if tenant_id and str(tenant_id).strip():
        return str(tenant_id).strip()
    return tenant_context.get() or "default"


def _resolve_user(user_id: Optional[str]) -> str:
    if user_id and str(user_id).strip():
        return str(user_id).strip()
    return user_context.get() or "default"


def _validate_session_id(session_id: str) -> str:
    cleaned = (session_id or "").strip()
    if not cleaned:
        raise ValueError("session_id 不能为空")
    return cleaned


class SessionStore:
    """Facade managing session metadata, user/tenant isolation, titles, and topic splits."""

    def __init__(
        self,
        db_path: str = "data/history/sessions.db",
        title_generator: Optional[SessionTitleGenerator] = None,
        backend: Optional[SessionBackend] = None,
    ):
        self.db_path = db_path
        self._title_generator = title_generator or session_title_generator
        self._backend: SessionBackend = backend or SQLiteSessionBackend(db_path=db_path)
        self.backend_name: str = self._backend.backend_name

    def _connect(self):
        return self._backend._connect()

    def has_session(self, session_id: str) -> bool:
        """Check whether session_id already exists regardless of owner."""
        return self._backend.has_session(_validate_session_id(session_id))

    def insert_legacy_session(
        self,
        *,
        session_id: str,
        tenant_id: Optional[str] = None,
        user_id: Optional[str] = None,
        domain: str,
        title: str,
        preview: str,
        message_count: int,
        created_at: str,
        updated_at: str,
        is_test: Optional[bool] = None,
    ) -> bool:
        """Insert a backfilled session row idempotently across backends."""
        sid = _validate_session_id(session_id)
        return self._backend.insert_legacy_session(
            session_id=sid,
            tenant_id=_resolve_tenant(tenant_id),
            user_id=_resolve_user(user_id),
            domain=domain,
            title=title,
            preview=preview,
            message_count=message_count,
            created_at=created_at,
            updated_at=updated_at,
            is_test=detect_is_test_session(sid, is_test),
        )

    def record_turn(
        self,
        session_id: str,
        user_message: str,
        ai_reply: str,
        *,
        domain: str = "audit",
        tenant_id: Optional[str] = None,
        user_id: Optional[str] = None,
        is_test: Optional[bool] = None,
    ) -> Dict[str, Any]:
        """Upsert session metadata for a completed turn and indicate T1 refinement need."""
        sid = _validate_session_id(session_id)
        substantive = is_substantive_message(user_message)
        preview = pii_scrubber.mask_sensitive_data(user_message or "").replace("\n", " ").strip()[:120]
        result = self._backend.upsert_turn(
            session_id=sid,
            tenant_id=_resolve_tenant(tenant_id),
            user_id=_resolve_user(user_id),
            domain=domain,
            fallback_title=build_fallback_title(user_message),
            substantive=substantive,
            preview=preview,
            now=_utc_now_iso(),
            is_test=detect_is_test_session(sid, is_test),
        )
        result["should_refine_title"] = bool(result["title_source"] == "fallback" and substantive)
        return result

    def update_title_from_llm(self, session_id: str, title: str, *, force: bool = False) -> bool:
        """Persist T1 LLM title unless user manually locked the session title."""
        sid = _validate_session_id(session_id)
        cleaned = sanitize_title(title, max_len=20)
        if not cleaned:
            return False
        return self._backend.update_title_from_llm(sid, cleaned, _utc_now_iso(), force=force)

    def get_session(
        self,
        session_id: str,
        *,
        tenant_id: Optional[str] = None,
        user_id: Optional[str] = None,
    ) -> Optional[Dict[str, Any]]:
        """Retrieve session metadata scoped by tenant and user."""
        sid = _validate_session_id(session_id)
        return self._backend.fetch_session(sid, _resolve_tenant(tenant_id), _resolve_user(user_id))

    def list_sessions(
        self,
        *,
        tenant_id: Optional[str] = None,
        user_id: Optional[str] = None,
        domain: Optional[str] = None,
        query: Optional[str] = None,
        include_archived: bool = False,
        include_test: bool = False,
        limit: int = 50,
        offset: int = 0,
    ) -> Dict[str, Any]:
        """List paginated sessions scoped by tenant/user ordered by pinned and recency."""
        items, total = self._backend.list_sessions(
            tenant_id=_resolve_tenant(tenant_id),
            user_id=_resolve_user(user_id),
            domain=domain,
            query=query,
            include_archived=include_archived,
            include_test=include_test,
            limit=limit,
            offset=offset,
        )
        return {"items": items, "total": total, "limit": limit, "offset": offset}

    def list_session_clusters(
        self,
        *,
        by: str = "time",
        tenant_id: Optional[str] = None,
        user_id: Optional[str] = None,
        domain: Optional[str] = None,
        include_archived: bool = False,
        include_test: bool = False,
    ) -> Dict[str, Any]:
        """Aggregate sessions into time buckets or normalized content clusters for batch cleanup."""
        sessions = self._backend.list_all_sessions(
            tenant_id=_resolve_tenant(tenant_id),
            user_id=_resolve_user(user_id),
            include_archived=include_archived,
            include_test=include_test,
            domain=domain,
        )
        clusters = cluster_sessions(sessions, by=by)
        return {"by": by, "total_sessions": len(sessions), "clusters": clusters}

    async def cleanup_sessions(
        self,
        *,
        mode: str,
        tenant_id: Optional[str] = None,
        user_id: Optional[str] = None,
        history_mgr=None,
        checkpointer=None,
        before_days: Optional[int] = None,
        before_iso: Optional[str] = None,
        cluster_key: Optional[str] = None,
        query: Optional[str] = None,
        session_ids: Optional[List[str]] = None,
        include_test: bool = False,
        include_archived: bool = True,
        exclude_pinned: bool = True,
        dry_run: bool = False,
    ) -> Dict[str, Any]:
        """Batch-delete test sessions or sessions matched by time/content/IDs with pinned protection."""
        return await execute_session_cleanup(
            self,
            mode=mode,
            tenant_id=_resolve_tenant(tenant_id),
            user_id=_resolve_user(user_id),
            history_mgr=history_mgr,
            checkpointer=checkpointer,
            before_days=before_days,
            before_iso=before_iso,
            cluster_key=cluster_key,
            query=query,
            session_ids=session_ids,
            include_test=include_test,
            include_archived=include_archived,
            exclude_pinned=exclude_pinned,
            dry_run=dry_run,
        )

    def update_session(
        self,
        session_id: str,
        *,
        title: Optional[str] = None,
        pinned: Optional[bool] = None,
        archived: Optional[bool] = None,
        tenant_id: Optional[str] = None,
        user_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Update session title (locking as manual), pinned flag, or archived flag."""
        sid = _validate_session_id(session_id)
        cleaned_title: Optional[str] = None
        if title is not None:
            cleaned_title = sanitize_title(title, max_len=40)
            if not cleaned_title:
                raise ValueError("会话标题不能为空")

        updated = self._backend.update_session(
            sid,
            tenant_id=_resolve_tenant(tenant_id),
            user_id=_resolve_user(user_id),
            now=_utc_now_iso(),
            title=cleaned_title,
            pinned=pinned,
            archived=archived,
        )
        if updated is None:
            raise KeyError(sid)
        return updated

    def delete_session(
        self,
        session_id: str,
        *,
        tenant_id: Optional[str] = None,
        user_id: Optional[str] = None,
        history_mgr=None,
    ) -> bool:
        """Delete session metadata and optional JSON message history."""
        sid = _validate_session_id(session_id)
        deleted = self._backend.delete_session(
            sid, tenant_id=_resolve_tenant(tenant_id), user_id=_resolve_user(user_id)
        )
        if deleted and history_mgr is not None:
            history_mgr.delete_history(sid)
        return deleted

    async def delete_session_cascade(
        self,
        session_id: str,
        *,
        tenant_id: Optional[str] = None,
        user_id: Optional[str] = None,
        history_mgr=None,
        checkpointer=None,
    ) -> bool:
        """Delete session metadata, message history, and LangGraph checkpointer thread."""
        deleted = self.delete_session(
            session_id, tenant_id=tenant_id, user_id=user_id, history_mgr=history_mgr
        )
        if deleted and checkpointer is not None and hasattr(checkpointer, "adelete_thread"):
            try:
                await checkpointer.adelete_thread(session_id)
            except Exception as exc:
                logger.warning(f"[SessionStore] Failed to delete checkpointer thread {session_id}: {exc}")
        return deleted

    async def refine_title_in_background(
        self,
        session_id: str,
        user_message: str,
        ai_reply: str,
        *,
        domain: str = "audit",
        force: bool = False,
    ) -> Optional[str]:
        """Run T1 async LLM title refinement and persist unless manually locked."""
        row = self._backend.fetch_session(_validate_session_id(session_id))
        if row is None:
            return None
        if not force and row["title_source"] != "fallback":
            return None
        refined = await self._title_generator.generate_llm_title(user_message, ai_reply, domain=domain)
        if not refined:
            return None
        if self.update_title_from_llm(session_id, refined, force=force):
            return refined
        return None

    def get_organized_topics(
        self,
        session_id: str,
        *,
        tenant_id: Optional[str] = None,
        user_id: Optional[str] = None,
    ) -> Optional[Dict[str, Any]]:
        """Retrieve cached topic/noise organization for an existing user session."""
        sid = _validate_session_id(session_id)
        session = self.get_session(sid, tenant_id=tenant_id, user_id=user_id)
        if session is None:
            raise KeyError(sid)
        org = self._backend.get_organizer(sid)
        if org is None:
            return None
        return {
            "session_id": sid,
            "mode": org["mode"],
            "source_message_count": org["source_message_count"],
            "is_stale": org["source_message_count"] != session["message_count"],
            "topics": org["topics"],
            "noise_turns": org["noise_turns"],
            "updated_at": org["updated_at"],
        }

    def save_organized_topics(
        self,
        session_id: str,
        organized: OrganizedSession,
        source_message_count: int,
    ) -> Dict[str, Any]:
        """Persist organized topic clusters and noise entries in backend cache."""
        sid = _validate_session_id(session_id)
        now = _utc_now_iso()
        topics_payload = [t.model_dump() for t in organized.topics]
        noise_payload = [n.model_dump() for n in organized.noise_turns]
        self._backend.save_organizer(
            sid,
            source_message_count,
            organized.mode,
            json.dumps(topics_payload, ensure_ascii=False),
            json.dumps(noise_payload, ensure_ascii=False),
            now,
        )
        return {
            "session_id": sid,
            "mode": organized.mode,
            "source_message_count": source_message_count,
            "is_stale": False,
            "topics": topics_payload,
            "noise_turns": noise_payload,
            "updated_at": now,
        }

    async def organize_session(
        self,
        session_id: str,
        history_mgr,
        *,
        organizer: Optional[ConversationOrganizer] = None,
        force: bool = False,
        tenant_id: Optional[str] = None,
        user_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Organize session turns into topics and noise, using cache when fresh."""
        sid = _validate_session_id(session_id)
        session = self.get_session(sid, tenant_id=tenant_id, user_id=user_id)
        if session is None:
            raise KeyError(sid)
        messages = history_mgr.get_history(sid, auto_recover=False)
        turns = extract_turns(messages)
        turns_payload = [t.model_dump() for t in turns]

        if not force:
            cached = self.get_organized_topics(sid, tenant_id=tenant_id, user_id=user_id)
            if cached is not None and not cached["is_stale"]:
                return {**cached, "turns": turns_payload}

        org = organizer or conversation_organizer
        organized = await org.organize(messages, domain=session["domain"])
        saved = self.save_organized_topics(sid, organized, source_message_count=session["message_count"])
        return {**saved, "turns": turns_payload}

    def _create_split_child(
        self,
        parent_id: str,
        tenant: str,
        user: str,
        topic: Dict[str, Any],
        turns: List[Any],
        history_mgr,
    ) -> Dict[str, Any]:
        selected_turns = [turns[idx] for idx in topic["turn_indices"] if 0 <= idx < len(turns)]
        child_msgs = []
        for turn in selected_turns:
            child_msgs.append(HumanMessage(content=turn.user_message))
            child_msgs.append(AIMessage(content=turn.ai_message))
        child_id = f"{parent_id}__{topic['topic_id']}_{uuid.uuid4().hex[:6]}"
        history_mgr.save_messages(child_id, child_msgs)

        last_user = selected_turns[-1].user_message if selected_turns else topic["title"]
        preview = pii_scrubber.mask_sensitive_data(last_user).replace("\n", " ").strip()[:120]
        return self._backend.insert_child_session(
            child_id=child_id,
            tenant_id=tenant,
            user_id=user,
            domain=topic.get("domain") or "audit",
            title=topic["title"],
            preview=preview,
            message_count=len(child_msgs),
            parent_id=parent_id,
            now=_utc_now_iso(),
        )

    def split_session_by_topics(
        self,
        session_id: str,
        history_mgr,
        *,
        topic_ids: Optional[List[str]] = None,
        archive_source: bool = False,
        tenant_id: Optional[str] = None,
        user_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Materialize organized topics into independent sessions excluding noise."""
        sid = _validate_session_id(session_id)
        tenant = _resolve_tenant(tenant_id)
        user = _resolve_user(user_id)
        organized = self.get_organized_topics(sid, tenant_id=tenant, user_id=user)
        if organized is None:
            raise ValueError("请先执行对话主题整理后再拆分")
        topics = organized["topics"]
        if topic_ids is not None:
            allowed = set(topic_ids)
            topics = [t for t in topics if t["topic_id"] in allowed]
        if not topics:
            raise ValueError("未选择有效的待拆分主题")

        turns = extract_turns(history_mgr.get_history(sid, auto_recover=False))
        created = [self._create_split_child(sid, tenant, user, topic, turns, history_mgr) for topic in topics]
        if archive_source:
            self.update_session(sid, archived=True, tenant_id=tenant, user_id=user)
        return {"source_session_id": sid, "archived_source": archive_source, "created_sessions": created}


def create_session_store(
    backend: Optional[str] = None,
    *,
    db_path: str = "data/history/sessions.db",
    postgres_uri: Optional[str] = None,
) -> SessionStore:
    """Create SessionStore configured with SQLite or PostgreSQL backend."""
    resolved = create_session_backend(backend, db_path=db_path, postgres_uri=postgres_uri)
    return SessionStore(db_path=db_path, backend=resolved)


session_store = LazyProxy("session_store")
