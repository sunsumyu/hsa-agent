"""
app/core/memory/session_cleanup.py
==================================
Pure helpers for test-session detection, time/content session clustering,
and batch cleanup target selection with pinned-session protection.
"""

from __future__ import annotations

import os
import re
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional, Tuple

_TEST_ID_PREFIXES = ("test_", "test-", "sess-", "sess_", "legal-direct-", "legal-degraded-")
_TEST_EXACT_IDS = frozenset({"t1"})

_TIME_BUCKET_SPECS: Tuple[Tuple[str, str], ...] = (
    ("today", "今天"),
    ("yesterday", "昨天"),
    ("last_7_days", "近 7 天"),
    ("last_30_days", "近 30 天"),
    ("older", "30 天前"),
)


def is_test_session_id(session_id: str) -> bool:
    """Heuristically identify legacy/synthetic test session IDs."""
    sid = (session_id or "").strip().lower()
    return sid in _TEST_EXACT_IDS or sid.startswith(_TEST_ID_PREFIXES)


def detect_is_test_session(session_id: str, explicit: Optional[bool] = None) -> bool:
    """Resolve whether a session belongs to automated/eval testing."""
    if explicit is not None:
        return bool(explicit)
    if os.getenv("ARGUS_TEST_SESSION", "").strip().lower() in ("1", "true", "yes"):
        return True
    return is_test_session_id(session_id)


def _parse_iso_utc(raw: Optional[str]) -> Optional[datetime]:
    if not raw or not isinstance(raw, str):
        return None
    try:
        dt = datetime.fromisoformat(raw.replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(timezone.utc)
    except ValueError:
        return None


def _time_bucket_key(updated_at: Optional[str], ref_utc: datetime) -> str:
    dt = _parse_iso_utc(updated_at)
    if dt is None:
        return "older"
    ref_date = ref_utc.date()
    dt_date = dt.date()
    delta_days = (ref_date - dt_date).days
    if delta_days <= 0:
        return "today"
    if delta_days == 1:
        return "yesterday"
    if delta_days <= 7:
        return "last_7_days"
    if delta_days <= 30:
        return "last_30_days"
    return "older"


def _content_cluster_key(session: Dict[str, Any]) -> Tuple[str, str]:
    title = str(session.get("title") or "").strip()
    normalized = re.sub(r"[\s，。！？：；、“”‘’《》【】()（）\[\].,!?:;\"'-]+", "", title).lower()
    if not normalized:
        normalized = "untitled"
    label = title or "未命名对话"
    return normalized, label


def cluster_sessions(
    sessions: List[Dict[str, Any]],
    *,
    by: str = "time",
    now: Optional[datetime] = None,
) -> List[Dict[str, Any]]:
    """Group sessions by time bucket or normalized content topic."""
    ref_utc = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
    if by == "time":
        buckets: Dict[str, List[Dict[str, Any]]] = {k: [] for k, _ in _TIME_BUCKET_SPECS}
        for s in sessions:
            buckets[_time_bucket_key(s.get("updated_at"), ref_utc)].append(s)
        clusters = []
        for key, label in _TIME_BUCKET_SPECS:
            items = buckets[key]
            if not items:
                continue
            clusters.append(_summarize_cluster(key, label, items))
        return clusters

    grouped: Dict[str, Dict[str, Any]] = {}
    for s in sessions:
        key, label = _content_cluster_key(s)
        slot = grouped.setdefault(key, {"label": label, "items": []})
        slot["items"].append(s)
    clusters = [_summarize_cluster(k, v["label"], v["items"]) for k, v in grouped.items()]
    clusters.sort(key=lambda c: (c["count"], c["latest_updated_at"]), reverse=True)
    return clusters


def _summarize_cluster(cluster_key: str, label: str, items: List[Dict[str, Any]]) -> Dict[str, Any]:
    latest = max((str(s.get("updated_at") or "") for s in items), default="")
    previews: List[str] = []
    for s in items:
        pv = str(s.get("last_message_preview") or "").strip()
        if pv and pv not in previews:
            previews.append(pv)
        if len(previews) >= 3:
            break
    return {
        "cluster_key": cluster_key,
        "label": label,
        "count": len(items),
        "pinned_count": sum(1 for s in items if s.get("pinned")),
        "test_count": sum(1 for s in items if s.get("is_test")),
        "total_messages": sum(int(s.get("message_count") or 0) for s in items),
        "latest_updated_at": latest,
        "sample_previews": previews,
        "session_ids": [s["session_id"] for s in items],
    }


def _matches_time_cleanup(
    session: Dict[str, Any],
    *,
    before_days: Optional[int],
    before_iso: Optional[str],
    cluster_key: Optional[str],
    ref_utc: datetime,
) -> bool:
    if cluster_key:
        return _time_bucket_key(session.get("updated_at"), ref_utc) == cluster_key
    dt = _parse_iso_utc(session.get("updated_at"))
    if dt is None:
        return False
    if before_days is not None:
        return dt < (ref_utc - timedelta(days=max(0, int(before_days))))
    if before_iso:
        cutoff = _parse_iso_utc(before_iso)
        return cutoff is not None and dt < cutoff
    return False


def _matches_content_cleanup(
    session: Dict[str, Any],
    *,
    cluster_key: Optional[str],
    query: Optional[str],
) -> bool:
    if cluster_key:
        key, _ = _content_cluster_key(session)
        if key == cluster_key:
            return True
    if query and query.strip():
        q = query.strip().lower()
        title = str(session.get("title") or "").lower()
        preview = str(session.get("last_message_preview") or "").lower()
        return q in title or q in preview
    return False


def select_cleanup_targets(
    sessions: List[Dict[str, Any]],
    *,
    mode: str,
    before_days: Optional[int] = None,
    before_iso: Optional[str] = None,
    cluster_key: Optional[str] = None,
    query: Optional[str] = None,
    session_ids: Optional[List[str]] = None,
    exclude_pinned: bool = True,
    now: Optional[datetime] = None,
) -> Tuple[List[Dict[str, Any]], int]:
    """Select sessions matching cleanup criteria while optionally protecting pinned rows."""
    ref_utc = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
    id_set = set(session_ids or [])

    matched: List[Dict[str, Any]] = []
    for s in sessions:
        if mode == "test":
            if s.get("is_test"):
                matched.append(s)
        elif mode == "time":
            if _matches_time_cleanup(
                s, before_days=before_days, before_iso=before_iso, cluster_key=cluster_key, ref_utc=ref_utc
            ):
                matched.append(s)
        elif mode == "content":
            if _matches_content_cleanup(s, cluster_key=cluster_key, query=query):
                matched.append(s)
        elif mode == "ids":
            if s.get("session_id") in id_set:
                matched.append(s)

    if not exclude_pinned:
        return matched, 0
    targets = [s for s in matched if not s.get("pinned")]
    return targets, len(matched) - len(targets)


async def execute_session_cleanup(
    store: Any,
    *,
    mode: str,
    tenant_id: str,
    user_id: str,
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
    """Execute or preview batch session cleanup via SessionStore cascade deletion."""
    sessions = store._backend.list_all_sessions(
        tenant_id=tenant_id,
        user_id=user_id,
        include_archived=include_archived,
        include_test=(include_test or mode == "test"),
    )
    targets, skipped_pinned = select_cleanup_targets(
        sessions,
        mode=mode,
        before_days=before_days,
        before_iso=before_iso,
        cluster_key=cluster_key,
        query=query,
        session_ids=session_ids,
        exclude_pinned=exclude_pinned,
    )
    target_ids = [s["session_id"] for s in targets]
    deleted_count = 0
    if not dry_run:
        for sid in target_ids:
            if await store.delete_session_cascade(
                sid, tenant_id=tenant_id, user_id=user_id, history_mgr=history_mgr, checkpointer=checkpointer
            ):
                deleted_count += 1
    return {
        "mode": mode,
        "dry_run": dry_run,
        "matched_count": len(target_ids),
        "deleted_count": deleted_count,
        "skipped_pinned": skipped_pinned,
        "session_ids": target_ids,
    }
