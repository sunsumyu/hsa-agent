"""
app/core/memory/session_sql_base.py
===================================
Shared ANSI-SQL session repository base and row normalization helpers used by
both SQLiteSessionBackend and PostgresSessionBackend.
"""

from __future__ import annotations

import json
from abc import ABC, abstractmethod
from typing import Any, Dict, List, Optional, Tuple


def _row_keys(row: Any) -> set:
    if hasattr(row, "keys"):
        return set(row.keys())
    return set()


def normalize_session_row(row: Any) -> Dict[str, Any]:
    """Normalize sqlite3.Row or PostgreSQL dict_row into a unified session dict."""
    keys = _row_keys(row)
    user_val = row["user_id"] if ("user_id" in keys and row["user_id"]) else "default"
    return {
        "session_id": row["session_id"],
        "tenant_id": row["tenant_id"],
        "user_id": user_val,
        "domain": row["domain"],
        "title": row["title"],
        "title_source": row["title_source"],
        "last_message_preview": row["last_message_preview"],
        "message_count": int(row["message_count"]),
        "pinned": bool(row["pinned"]),
        "archived": bool(row["archived"]),
        "is_test": bool(row["is_test"]) if "is_test" in keys else False,
        "created_at": row["created_at"],
        "updated_at": row["updated_at"],
        "parent_session_id": row["parent_session_id"] if "parent_session_id" in keys else None,
    }


def extract_count(row: Any) -> int:
    """Extract COUNT(*)/scalar AS cnt across sqlite3.Row, dict_row, and tuple."""
    if row is None:
        return 0
    return int(row["cnt"] if hasattr(row, "keys") else row[0])


class _BaseSQLSessionBackend(ABC):
    """Shared ANSI-SQL session repository parameterized by placeholder style."""

    backend_name: str = "sql"
    _p: str = "?"
    _insert_ignore_prefix: str = "INSERT OR IGNORE"
    _insert_ignore_suffix: str = ""

    @abstractmethod
    def _connect(self) -> Any:
        """Open a DB-API connection."""

    @abstractmethod
    def init_schema(self) -> None:
        """Create/migrate required tables and indexes."""

    def fetch_session(
        self,
        session_id: str,
        tenant_id: Optional[str] = None,
        user_id: Optional[str] = None,
    ) -> Optional[Dict[str, Any]]:
        p = self._p
        clauses = [f"session_id = {p}"]
        params: List[Any] = [session_id]
        if tenant_id is not None:
            clauses.append(f"tenant_id = {p}")
            params.append(tenant_id)
        if user_id is not None:
            clauses.append(f"user_id = {p}")
            params.append(user_id)
        with self._connect() as conn:
            cur = conn.cursor()
            cur.execute(f"SELECT * FROM chat_sessions WHERE {' AND '.join(clauses)}", params)
            row = cur.fetchone()
        return normalize_session_row(row) if row is not None else None

    def has_session(self, session_id: str) -> bool:
        p = self._p
        with self._connect() as conn:
            cur = conn.cursor()
            cur.execute(f"SELECT 1 FROM chat_sessions WHERE session_id = {p}", (session_id,))
            return cur.fetchone() is not None

    def upsert_turn(
        self,
        *,
        session_id: str,
        tenant_id: str,
        user_id: str,
        domain: str,
        fallback_title: str,
        substantive: bool,
        preview: str,
        now: str,
        is_test: bool = False,
    ) -> Dict[str, Any]:
        p = self._p
        test_flag = int(bool(is_test))
        with self._connect() as conn:
            cur = conn.cursor()
            cur.execute(f"SELECT * FROM chat_sessions WHERE session_id = {p}", (session_id,))
            existing = cur.fetchone()
            if existing is None:
                cur.execute(
                    f"""
                    INSERT INTO chat_sessions (
                        session_id, tenant_id, user_id, domain, title, title_source,
                        last_message_preview, message_count, pinned, archived, is_test, created_at, updated_at
                    ) VALUES ({p}, {p}, {p}, {p}, {p}, 'fallback', {p}, 2, 0, 0, {p}, {p}, {p})
                    """,
                    (session_id, tenant_id, user_id, domain, fallback_title, preview, test_flag, now, now),
                )
            else:
                existing_dict = normalize_session_row(existing)
                if existing_dict["tenant_id"] != tenant_id or existing_dict["user_id"] != user_id:
                    raise PermissionError(f"会话 {session_id} 不属于当前用户")
                new_title = (
                    fallback_title
                    if existing_dict["title_source"] == "fallback"
                    and existing_dict["title"] == "新对话"
                    and substantive
                    else existing_dict["title"]
                )
                merged_test = 1 if (existing_dict.get("is_test") or is_test) else 0
                cur.execute(
                    f"""
                    UPDATE chat_sessions
                    SET title = {p}, last_message_preview = {p},
                        message_count = message_count + 2, is_test = {p}, updated_at = {p}
                    WHERE session_id = {p}
                    """,
                    (new_title, preview, merged_test, now, session_id),
                )
            conn.commit()
            cur.execute(f"SELECT * FROM chat_sessions WHERE session_id = {p}", (session_id,))
            row = cur.fetchone()
        return normalize_session_row(row)

    def update_title_from_llm(
        self,
        session_id: str,
        title: str,
        now: str,
        *,
        force: bool = False,
    ) -> bool:
        p = self._p
        lock_clause = "" if force else " AND title_source != 'manual'"
        with self._connect() as conn:
            cur = conn.cursor()
            cur.execute(
                f"UPDATE chat_sessions SET title = {p}, title_source = 'llm', updated_at = {p} "
                f"WHERE session_id = {p}{lock_clause}",
                (title, now, session_id),
            )
            conn.commit()
            return cur.rowcount > 0

    def list_sessions(
        self,
        *,
        tenant_id: str,
        user_id: str,
        domain: Optional[str],
        query: Optional[str],
        include_archived: bool,
        include_test: bool = False,
        limit: int,
        offset: int,
    ) -> Tuple[List[Dict[str, Any]], int]:
        p = self._p
        clauses = [f"tenant_id = {p}", f"user_id = {p}"]
        params: List[Any] = [tenant_id, user_id]
        if not include_archived:
            clauses.append("archived = 0")
        if not include_test:
            clauses.append("is_test = 0")
        if domain:
            clauses.append(f"domain = {p}")
            params.append(domain)
        if query and query.strip():
            like_kw = f"%{query.strip()}%"
            clauses.append(f"(title LIKE {p} OR last_message_preview LIKE {p})")
            params.extend([like_kw, like_kw])

        where_sql = " AND ".join(clauses)
        with self._connect() as conn:
            cur = conn.cursor()
            cur.execute(f"SELECT COUNT(*) AS cnt FROM chat_sessions WHERE {where_sql}", params)
            total = extract_count(cur.fetchone())
            cur.execute(
                f"SELECT * FROM chat_sessions WHERE {where_sql} "
                f"ORDER BY pinned DESC, updated_at DESC LIMIT {p} OFFSET {p}",
                [*params, limit, offset],
            )
            rows = cur.fetchall()
        return [normalize_session_row(r) for r in rows], total

    def list_all_sessions(
        self,
        *,
        tenant_id: str,
        user_id: str,
        include_archived: bool = False,
        include_test: bool = False,
        domain: Optional[str] = None,
    ) -> List[Dict[str, Any]]:
        p = self._p
        clauses = [f"tenant_id = {p}", f"user_id = {p}"]
        params: List[Any] = [tenant_id, user_id]
        if not include_archived:
            clauses.append("archived = 0")
        if not include_test:
            clauses.append("is_test = 0")
        if domain:
            clauses.append(f"domain = {p}")
            params.append(domain)
        where_sql = " AND ".join(clauses)
        with self._connect() as conn:
            cur = conn.cursor()
            cur.execute(
                f"SELECT * FROM chat_sessions WHERE {where_sql} ORDER BY pinned DESC, updated_at DESC",
                params,
            )
            rows = cur.fetchall()
        return [normalize_session_row(r) for r in rows]

    def update_session(
        self,
        session_id: str,
        *,
        tenant_id: str,
        user_id: str,
        now: str,
        title: Optional[str],
        pinned: Optional[bool],
        archived: Optional[bool],
    ) -> Optional[Dict[str, Any]]:
        p = self._p
        sets: List[str] = [f"updated_at = {p}"]
        params: List[Any] = [now]
        if title is not None:
            sets.extend([f"title = {p}", "title_source = 'manual'"])
            params.append(title)
        if pinned is not None:
            sets.append(f"pinned = {p}")
            params.append(int(bool(pinned)))
        if archived is not None:
            sets.append(f"archived = {p}")
            params.append(int(bool(archived)))

        params.extend([session_id, tenant_id, user_id])
        with self._connect() as conn:
            cur = conn.cursor()
            cur.execute(
                f"UPDATE chat_sessions SET {', '.join(sets)} "
                f"WHERE session_id = {p} AND tenant_id = {p} AND user_id = {p}",
                params,
            )
            conn.commit()
            if cur.rowcount == 0:
                return None
            cur.execute(f"SELECT * FROM chat_sessions WHERE session_id = {p}", (session_id,))
            row = cur.fetchone()
        return normalize_session_row(row) if row is not None else None

    def delete_session(self, session_id: str, *, tenant_id: str, user_id: str) -> bool:
        p = self._p
        with self._connect() as conn:
            cur = conn.cursor()
            cur.execute(
                f"DELETE FROM chat_sessions WHERE session_id = {p} AND tenant_id = {p} AND user_id = {p}",
                (session_id, tenant_id, user_id),
            )
            deleted = cur.rowcount > 0
            if deleted:
                cur.execute(f"DELETE FROM session_organizers WHERE session_id = {p}", (session_id,))
            conn.commit()
        return deleted

    def get_organizer(self, session_id: str) -> Optional[Dict[str, Any]]:
        p = self._p
        with self._connect() as conn:
            cur = conn.cursor()
            cur.execute(f"SELECT * FROM session_organizers WHERE session_id = {p}", (session_id,))
            row = cur.fetchone()
        if row is None:
            return None
        return {
            "mode": row["mode"],
            "source_message_count": int(row["source_message_count"]),
            "topics": json.loads(row["topics_json"]),
            "noise_turns": json.loads(row["noise_turns_json"]),
            "updated_at": row["updated_at"],
        }

    def save_organizer(
        self,
        session_id: str,
        source_message_count: int,
        mode: str,
        topics_json: str,
        noise_turns_json: str,
        now: str,
    ) -> None:
        p = self._p
        with self._connect() as conn:
            cur = conn.cursor()
            cur.execute(
                f"""
                INSERT INTO session_organizers (
                    session_id, source_message_count, mode, topics_json, noise_turns_json, updated_at
                ) VALUES ({p}, {p}, {p}, {p}, {p}, {p})
                ON CONFLICT(session_id) DO UPDATE SET
                    source_message_count = excluded.source_message_count,
                    mode = excluded.mode,
                    topics_json = excluded.topics_json,
                    noise_turns_json = excluded.noise_turns_json,
                    updated_at = excluded.updated_at
                """,
                (session_id, source_message_count, mode, topics_json, noise_turns_json, now),
            )
            conn.commit()

    def insert_child_session(
        self,
        *,
        child_id: str,
        tenant_id: str,
        user_id: str,
        domain: str,
        title: str,
        preview: str,
        message_count: int,
        parent_id: str,
        now: str,
    ) -> Dict[str, Any]:
        p = self._p
        with self._connect() as conn:
            cur = conn.cursor()
            cur.execute(
                f"""
                INSERT INTO chat_sessions (
                    session_id, tenant_id, user_id, domain, title, title_source,
                    last_message_preview, message_count, pinned, archived, parent_session_id, created_at, updated_at
                ) VALUES ({p}, {p}, {p}, {p}, {p}, 'llm', {p}, {p}, 0, 0, {p}, {p}, {p})
                """,
                (child_id, tenant_id, user_id, domain, title, preview, message_count, parent_id, now, now),
            )
            conn.commit()
            cur.execute(f"SELECT * FROM chat_sessions WHERE session_id = {p}", (child_id,))
            row = cur.fetchone()
        return normalize_session_row(row)

    def insert_legacy_session(
        self,
        *,
        session_id: str,
        tenant_id: str,
        user_id: str,
        domain: str,
        title: str,
        preview: str,
        message_count: int,
        created_at: str,
        updated_at: str,
        is_test: bool = False,
    ) -> bool:
        p = self._p
        sql = (
            f"{self._insert_ignore_prefix} INTO chat_sessions ("
            "session_id, tenant_id, user_id, domain, title, title_source, "
            "last_message_preview, message_count, pinned, archived, is_test, parent_session_id, created_at, updated_at"
            f") VALUES ({p}, {p}, {p}, {p}, {p}, 'fallback', {p}, {p}, 0, 0, {p}, NULL, {p}, {p})"
            f"{self._insert_ignore_suffix}"
        )
        with self._connect() as conn:
            cur = conn.cursor()
            cur.execute(
                sql,
                (
                    session_id,
                    tenant_id,
                    user_id,
                    domain,
                    title,
                    preview,
                    message_count,
                    int(bool(is_test)),
                    created_at,
                    updated_at,
                ),
            )
            conn.commit()
            return cur.rowcount > 0
