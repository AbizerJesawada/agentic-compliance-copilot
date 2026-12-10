"""Conversation and answer-feedback contract for the multi-replica branch.

SQLite delegates to the shipped services. Postgres mirrors the same ownership,
ordering and bounded-history semantics against the core schema; it is not wired
into the API yet.
"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Protocol

from app.core.config import settings
from app.services import conversation_memory, user_feedback


class MessagingStore(Protocol):
    def load_conversation(self, session_id: str, owner: str) -> list[dict]: ...
    def save_conversation_turn(self, session_id: str, query: str, answer: str, owner: str) -> None: ...
    def list_conversation_sessions(self, owner: str) -> list[dict]: ...
    def save_answer_feedback(self, session_id, query, helpful, owner, comment=None) -> dict: ...
    def list_answer_feedback(self, owner: str, helpful=None, include_legacy=False) -> list[dict]: ...


class SQLiteMessagingStore:
    def load_conversation(self, session_id, owner):
        return conversation_memory.load_conversation(session_id, owner)

    def save_conversation_turn(self, session_id, query, answer, owner):
        return conversation_memory.save_conversation_turn(session_id, query, answer, owner)

    def list_conversation_sessions(self, owner):
        return conversation_memory.list_conversation_sessions(owner)

    def save_answer_feedback(self, session_id, query, helpful, owner, comment=None):
        return user_feedback.save_answer_feedback(session_id, query, helpful, owner, comment)

    def list_answer_feedback(self, owner, helpful=None, include_legacy=False):
        return user_feedback.list_answer_feedback(owner, helpful, include_legacy)


class PostgresMessagingStore:
    def __init__(self, url: str):
        self.url = url

    def _connect(self):
        try:
            import psycopg
            from psycopg.rows import dict_row
        except ImportError as error:
            raise RuntimeError(
                "psycopg is required for the Postgres messaging store. "
                "Install backend/requirements-scaling.txt."
            ) from error
        return psycopg.connect(self.url, row_factory=dict_row)

    def load_conversation(self, session_id: str, owner: str) -> list[dict]:
        key = conversation_memory.owner_key(owner)
        with self._connect() as connection:
            rows = connection.execute(
                "SELECT role, content, created_at FROM conversation_messages "
                "WHERE owner = %s AND session_id = %s ORDER BY sequence",
                (key, session_id),
            ).fetchall()
        return [
            {"role": row["role"], "content": row["content"], "created_at": row["created_at"]}
            for row in rows
        ]

    def save_conversation_turn(self, session_id: str, query: str, answer: str, owner: str) -> None:
        conversation_memory.session_key(owner, session_id)
        key = conversation_memory.owner_key(owner)
        timestamp = datetime.now(timezone.utc)
        limit = max(2, settings.max_conversation_messages)
        with self._connect() as connection, connection.cursor() as cursor:
            cursor.executemany(
                "INSERT INTO conversation_messages (owner, session_id, role, content, created_at) "
                "VALUES (%s, %s, %s, %s, %s)",
                [
                    (key, session_id, "user", query, timestamp),
                    (key, session_id, "assistant", answer, timestamp),
                ],
            )
            cursor.execute(
                "DELETE FROM conversation_messages WHERE owner = %s AND session_id = %s "
                "AND sequence NOT IN ("
                "SELECT sequence FROM conversation_messages WHERE owner = %s AND session_id = %s "
                "ORDER BY sequence DESC LIMIT %s)",
                (key, session_id, key, session_id, limit),
            )

    def list_conversation_sessions(self, owner: str) -> list[dict]:
        key = conversation_memory.owner_key(owner)
        with self._connect() as connection:
            rows = connection.execute(
                "SELECT m.session_id, COUNT(*) AS message_count, "
                "(SELECT content FROM conversation_messages t "
                " WHERE t.owner = m.owner AND t.session_id = m.session_id AND t.role = 'user' "
                " ORDER BY sequence LIMIT 1) AS title, "
                "(SELECT content FROM conversation_messages t "
                " WHERE t.owner = m.owner AND t.session_id = m.session_id "
                " ORDER BY sequence DESC LIMIT 1) AS last_message, "
                "(SELECT created_at FROM conversation_messages t "
                " WHERE t.owner = m.owner AND t.session_id = m.session_id "
                " ORDER BY sequence DESC LIMIT 1) AS updated_at "
                "FROM conversation_messages m WHERE m.owner = %s "
                "GROUP BY m.owner, m.session_id",
                (key,),
            ).fetchall()
        sessions = [
            {
                "session_id": row["session_id"],
                "title": row["title"] or "Untitled conversation",
                "message_count": int(row["message_count"]),
                "last_message": row["last_message"] or "",
                "updated_at": row["updated_at"].isoformat() if row["updated_at"] else "",
            }
            for row in rows
        ]
        return sorted(sessions, key=lambda session: session["updated_at"], reverse=True)

    def save_answer_feedback(self, session_id, query, helpful, owner, comment=None) -> dict:
        from uuid import uuid4

        entry = {
            "id": str(uuid4()),
            "owner": owner,
            "session_id": session_id,
            "query": query,
            "helpful": bool(helpful),
            "comment": comment,
            "created_at": datetime.now(timezone.utc),
        }
        with self._connect() as connection:
            connection.execute(
                "INSERT INTO answer_feedback "
                "(id, owner, session_id, query, helpful, comment, created_at) "
                "VALUES (%s, %s, %s, %s, %s, %s, %s)",
                (entry["id"], owner, session_id, query, entry["helpful"], comment, entry["created_at"]),
            )
        return entry

    def list_answer_feedback(self, owner, helpful=None, include_legacy=False) -> list[dict]:
        sql = "SELECT * FROM answer_feedback WHERE (owner = %s"
        parameters: list[object] = [owner]
        if include_legacy:
            sql += " OR owner = 'legacy'"
        sql += ")"
        if helpful is not None:
            sql += " AND helpful = %s"
            parameters.append(bool(helpful))
        sql += " ORDER BY created_at DESC"
        with self._connect() as connection:
            rows = connection.execute(sql, tuple(parameters)).fetchall()
        return [
            {
                "id": row["id"], "owner": row["owner"], "session_id": row["session_id"],
                "query": row["query"], "helpful": bool(row["helpful"]),
                "comment": row["comment"], "created_at": row["created_at"],
            }
            for row in rows
        ]
