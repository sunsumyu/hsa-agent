"""
app/api/routes/sessions.py
==========================
Thin controller for conversation session list, detail, rename/pin/archive,
cascade deletion, and manual/background title regeneration.
"""

from __future__ import annotations

from typing import List, Optional

from fastapi import APIRouter, Query, Request
from pydantic import BaseModel, Field

from app.api.envelope import ResponseEnvelope
from app.core.memory.history import history_manager
from app.core.memory.session_store import session_store

router = APIRouter()


class SessionUpdateDTO(BaseModel):
    """Payload for updating session title, pinned flag, or archived flag."""

    title: Optional[str] = Field(default=None, description="Manual conversation title")
    pinned: Optional[bool] = Field(default=None, description="Pin conversation to top")
    archived: Optional[bool] = Field(default=None, description="Archive conversation")


class SessionSplitDTO(BaseModel):
    """Payload for splitting organized session topics into child sessions."""

    topic_ids: Optional[List[str]] = Field(default=None, description="Topic IDs to split (all if omitted)")
    archive_source: bool = Field(default=False, description="Archive source session after split")


def _extract_checkpointer(request: Request):
    app_state = getattr(getattr(request, "app", None), "state", None)
    return getattr(app_state, "saver", None) if app_state else None


def _extract_user_id(request: Request, explicit: Optional[str] = None) -> Optional[str]:
    if explicit and explicit.strip():
        return explicit.strip()
    headers = getattr(request, "headers", None)
    if headers:
        raw = headers.get("X-User-Id")
        if raw and str(raw).strip():
            return str(raw).strip()
    return None


@router.get("/agent/sessions")
@router.get("/ins-fqz/agent/sessions")
async def list_sessions(
    request: Request,
    domain: Optional[str] = Query(default=None),
    q: Optional[str] = Query(default=None),
    include_archived: bool = Query(default=False),
    user_id: Optional[str] = Query(default=None),
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
):
    """List paginated conversation sessions ordered by pinned status and recency."""
    result = session_store.list_sessions(
        user_id=_extract_user_id(request, user_id),
        domain=domain,
        query=q,
        include_archived=include_archived,
        limit=limit,
        offset=offset,
    )
    return ResponseEnvelope.success(data=result)


@router.post("/agent/sessions/backfill")
@router.post("/ins-fqz/agent/sessions/backfill")
async def backfill_sessions(request: Request):
    """Index legacy JSON conversation files into the session metadata store."""
    from app.core.memory.session_backfill import backfill_legacy_history

    result = backfill_legacy_history(
        session_store, history_manager, user_id=_extract_user_id(request)
    )
    return ResponseEnvelope.success(data=result)


@router.get("/agent/sessions/{session_id}")
@router.get("/ins-fqz/agent/sessions/{session_id}")
async def get_session_detail(session_id: str, request: Request):
    """Return session metadata together with filtered user/ai message history."""
    session = session_store.get_session(session_id, user_id=_extract_user_id(request))
    if session is None:
        raise KeyError(session_id)
    history = history_manager.get_history(session_id, auto_recover=False)
    messages = [
        {"role": "user" if msg.type == "human" else "ai", "content": msg.content}
        for msg in history
        if msg.type in ("human", "ai", "assistant")
    ]
    return ResponseEnvelope.success(data={**session, "messages": messages})


@router.patch("/agent/sessions/{session_id}")
@router.patch("/ins-fqz/agent/sessions/{session_id}")
async def patch_session(session_id: str, dto: SessionUpdateDTO, request: Request):
    """Update session title (locking as manual), pinned flag, or archived flag."""
    updated = session_store.update_session(
        session_id,
        title=dto.title,
        pinned=dto.pinned,
        archived=dto.archived,
        user_id=_extract_user_id(request),
    )
    return ResponseEnvelope.success(data=updated)


@router.delete("/agent/sessions/{session_id}")
@router.delete("/ins-fqz/agent/sessions/{session_id}")
async def delete_session(session_id: str, request: Request):
    """Delete session metadata, history JSON file, and LangGraph checkpointer thread."""
    checkpointer = _extract_checkpointer(request)
    deleted = await session_store.delete_session_cascade(
        session_id,
        user_id=_extract_user_id(request),
        history_mgr=history_manager,
        checkpointer=checkpointer,
    )
    if not deleted:
        raise KeyError(session_id)
    return ResponseEnvelope.success(data={"session_id": session_id, "deleted": True})


@router.post("/agent/sessions/{session_id}/regenerate-title")
@router.post("/ins-fqz/agent/sessions/{session_id}/regenerate-title")
async def regenerate_session_title(session_id: str, request: Request, force: bool = Query(default=True)):
    """Regenerate session title using the async LLM title refiner."""
    user_id = _extract_user_id(request)
    session = session_store.get_session(session_id, user_id=user_id)
    if session is None:
        raise KeyError(session_id)
    history = history_manager.get_history(session_id, auto_recover=False)
    first_user = next((str(m.content) for m in history if m.type == "human"), "") or session["last_message_preview"]
    first_ai = next((str(m.content) for m in history if m.type in ("ai", "assistant")), "")
    await session_store.refine_title_in_background(
        session_id,
        first_user,
        first_ai,
        domain=session["domain"],
        force=force,
    )
    updated = session_store.get_session(session_id, user_id=user_id)
    return ResponseEnvelope.success(data=updated)


@router.post("/agent/sessions/{session_id}/organize")
@router.post("/ins-fqz/agent/sessions/{session_id}/organize")
async def organize_session_topics(session_id: str, request: Request, force: bool = Query(default=False)):
    """Organize session conversation into clean semantic topics and noise bucket."""
    result = await session_store.organize_session(
        session_id, history_manager, force=force, user_id=_extract_user_id(request)
    )
    return ResponseEnvelope.success(data=result)


@router.get("/agent/sessions/{session_id}/topics")
@router.get("/ins-fqz/agent/sessions/{session_id}/topics")
async def get_session_topics(session_id: str, request: Request):
    """Retrieve cached topic and noise classification for the specified session."""
    result = session_store.get_organized_topics(session_id, user_id=_extract_user_id(request))
    if result is None:
        return ResponseEnvelope.success(data={"session_id": session_id, "organized": False, "topics": [], "noise_turns": []})
    from app.core.memory.conversation_organizer import extract_turns

    turns = [t.model_dump() for t in extract_turns(history_manager.get_history(session_id, auto_recover=False))]
    return ResponseEnvelope.success(data={**result, "organized": True, "turns": turns})


@router.post("/agent/sessions/{session_id}/split")
@router.post("/ins-fqz/agent/sessions/{session_id}/split")
async def split_session_topics(session_id: str, dto: SessionSplitDTO, request: Request):
    """Materialize selected organized topics into independent sessions excluding noise."""
    result = session_store.split_session_by_topics(
        session_id,
        history_manager,
        topic_ids=dto.topic_ids,
        archive_source=dto.archive_source,
        user_id=_extract_user_id(request),
    )
    return ResponseEnvelope.success(data=result)
