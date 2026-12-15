"""
app/api/routes/sessions.py
==========================
Thin controller for conversation session list, detail, rename/pin/archive,
cascade deletion, and manual/background title regeneration.

会话标题、话题标题与摘要属 LLM 生成文本：下发前经出口门禁整文过滤（见 app/api/egress）。
"""

from __future__ import annotations

from typing import Any, List, Literal, Optional

from fastapi import APIRouter, Depends, Query, Request
from pydantic import BaseModel, Field

from app.api.egress import filter_answer_text, history_messages_for_client
from app.api.envelope import ResponseEnvelope
from app.core.governance.human_gate import require_human_confirm
from app.core.memory.history import history_manager
from app.core.memory.session_store import session_store

router = APIRouter()

# LLM 生成的自由文本字段（标识符、时间戳等机器字段一律不碰；用户手改的标题 title_source == "manual" 保持原样）
_LLM_TEXT_FIELDS = ("title", "summary", "reason", "label")


def _gate_llm_text(value: Any, *, domain: Optional[str] = None) -> Any:
    """LLM 生成的标题、话题与摘要下发前过整文门禁（与流式出口同一档位），其余字段原样返回。

    修复前落盘的旧会话历史里仍有内部标识符，LLM 据此拟定的标题与话题可能回显，故在此出口兜底。
    """
    if isinstance(value, list):
        return [_gate_llm_text(item, domain=domain) for item in value]
    if not isinstance(value, dict):
        return value
    gated = {key: _gate_llm_text(item, domain=domain) for key, item in value.items()}
    scope = gated.get("domain") or domain
    if isinstance(gated.get("ai_message"), str):  # 历史里的 AI 轮次：读取时再过门禁
        gated["ai_message"] = filter_answer_text(gated["ai_message"], domain=scope)
    if isinstance(gated.get("key_entities"), list):
        gated["key_entities"] = [filter_answer_text(entity, domain=scope) for entity in gated["key_entities"]]
    if isinstance(gated.get("sample_previews"), list):
        gated["sample_previews"] = [filter_answer_text(pv, domain=scope) for pv in gated["sample_previews"]]
    if gated.get("title_source") != "manual":
        for field in _LLM_TEXT_FIELDS:
            if isinstance(gated.get(field), str):
                gated[field] = filter_answer_text(gated[field], domain=scope)
    return gated


class SessionUpdateDTO(BaseModel):
    """Payload for updating session title, pinned flag, or archived flag."""

    title: Optional[str] = Field(default=None, description="Manual conversation title")
    pinned: Optional[bool] = Field(default=None, description="Pin conversation to top")
    archived: Optional[bool] = Field(default=None, description="Archive conversation")


class SessionSplitDTO(BaseModel):
    """Payload for splitting organized session topics into child sessions."""

    topic_ids: Optional[List[str]] = Field(default=None, description="Topic IDs to split (all if omitted)")
    archive_source: bool = Field(default=False, description="Archive source session after split")


class SessionCleanupDTO(BaseModel):
    """Payload for batch cleaning test sessions or time/content session clusters."""

    mode: Literal["test", "time", "content", "ids"] = Field(description="Cleanup mode")
    before_days: Optional[int] = Field(default=None, ge=0, description="Delete sessions older than N days")
    before_iso: Optional[str] = Field(default=None, description="Delete sessions updated before ISO timestamp")
    cluster_key: Optional[str] = Field(default=None, description="Target time bucket or content cluster key")
    query: Optional[str] = Field(default=None, description="Content keyword match in title or preview")
    session_ids: Optional[List[str]] = Field(default=None, description="Explicit session IDs when mode='ids'")
    include_test: bool = Field(default=False, description="Include test sessions in time/content/ids cleanup")
    include_archived: bool = Field(default=True, description="Include archived sessions in cleanup")
    exclude_pinned: bool = Field(default=True, description="Protect pinned sessions from batch cleanup")
    dry_run: bool = Field(default=False, description="Preview matched sessions without deleting")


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
async def list_sessions(
    request: Request,
    domain: Optional[str] = Query(default=None),
    q: Optional[str] = Query(default=None),
    include_archived: bool = Query(default=False),
    include_test: bool = Query(default=False),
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
        include_test=include_test,
        limit=limit,
        offset=offset,
    )
    return ResponseEnvelope.success(data=_gate_llm_text(result))


@router.get("/agent/sessions/clusters")
async def list_session_clusters(
    request: Request,
    by: Literal["time", "content"] = Query(default="time"),
    domain: Optional[str] = Query(default=None),
    include_archived: bool = Query(default=False),
    include_test: bool = Query(default=False),
    user_id: Optional[str] = Query(default=None),
):
    """Aggregate sessions by time bucket or content topic for batch cleanup."""
    result = session_store.list_session_clusters(
        by=by,
        user_id=_extract_user_id(request, user_id),
        domain=domain,
        include_archived=include_archived,
        include_test=include_test,
    )
    return ResponseEnvelope.success(data=_gate_llm_text(result))


@router.post("/agent/sessions/cleanup", dependencies=[Depends(require_human_confirm("session_cleanup_or_delete"))])
async def cleanup_sessions(dto: SessionCleanupDTO, request: Request):
    """Batch-delete test sessions or sessions matched by time/content cluster."""
    result = await session_store.cleanup_sessions(
        mode=dto.mode,
        user_id=_extract_user_id(request),
        history_mgr=history_manager,
        checkpointer=_extract_checkpointer(request),
        before_days=dto.before_days,
        before_iso=dto.before_iso,
        cluster_key=dto.cluster_key,
        query=dto.query,
        session_ids=dto.session_ids,
        include_test=dto.include_test,
        include_archived=dto.include_archived,
        exclude_pinned=dto.exclude_pinned,
        dry_run=dto.dry_run,
    )
    return ResponseEnvelope.success(data=result)


@router.post("/agent/sessions/backfill")
async def backfill_sessions(request: Request):
    """Index legacy JSON conversation files into the session metadata store."""
    from app.core.memory.session_backfill import backfill_legacy_history

    result = backfill_legacy_history(
        session_store, history_manager, user_id=_extract_user_id(request)
    )
    return ResponseEnvelope.success(data=result)


@router.get("/agent/sessions/{session_id}")
async def get_session_detail(session_id: str, request: Request):
    """Return session metadata together with filtered user/ai message history."""
    session = session_store.get_session(session_id, user_id=_extract_user_id(request))
    if session is None:
        raise KeyError(session_id)
    history = history_manager.get_history(session_id, auto_recover=False)
    return ResponseEnvelope.success(
        data={
            **_gate_llm_text(session),
            "messages": history_messages_for_client(history, domain=session.get("domain")),
        }
    )


@router.patch("/agent/sessions/{session_id}")
async def patch_session(session_id: str, dto: SessionUpdateDTO, request: Request):
    """Update session title (locking as manual), pinned flag, or archived flag."""
    updated = session_store.update_session(
        session_id,
        title=dto.title,
        pinned=dto.pinned,
        archived=dto.archived,
        user_id=_extract_user_id(request),
    )
    return ResponseEnvelope.success(data=_gate_llm_text(updated))


@router.delete("/agent/sessions/{session_id}", dependencies=[Depends(require_human_confirm("session_cleanup_or_delete"))])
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
    return ResponseEnvelope.success(data=_gate_llm_text(updated))


@router.post("/agent/sessions/{session_id}/organize")
async def organize_session_topics(session_id: str, request: Request, force: bool = Query(default=False)):
    """Organize session conversation into clean semantic topics and noise bucket."""
    result = await session_store.organize_session(
        session_id, history_manager, force=force, user_id=_extract_user_id(request)
    )
    return ResponseEnvelope.success(data=_gate_llm_text(result))


@router.get("/agent/sessions/{session_id}/topics")
async def get_session_topics(session_id: str, request: Request):
    """Retrieve cached topic and noise classification for the specified session."""
    result = session_store.get_organized_topics(session_id, user_id=_extract_user_id(request))
    if result is None:
        return ResponseEnvelope.success(data={"session_id": session_id, "organized": False, "topics": [], "noise_turns": []})
    from app.core.memory.conversation_organizer import extract_turns

    turns = [t.model_dump() for t in extract_turns(history_manager.get_history(session_id, auto_recover=False))]
    return ResponseEnvelope.success(data=_gate_llm_text({**result, "organized": True, "turns": turns}))


@router.post("/agent/sessions/{session_id}/split")
async def split_session_topics(session_id: str, dto: SessionSplitDTO, request: Request):
    """Materialize selected organized topics into independent sessions excluding noise."""
    result = session_store.split_session_by_topics(
        session_id,
        history_manager,
        topic_ids=dto.topic_ids,
        archive_source=dto.archive_source,
        user_id=_extract_user_id(request),
    )
    return ResponseEnvelope.success(data=_gate_llm_text(result))
