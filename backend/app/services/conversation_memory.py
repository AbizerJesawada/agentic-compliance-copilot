"""Conversation history stored as individual rows.

Sessions are bounded so a long-running chat cannot grow without limit. Legacy
``workspace_state`` chat payloads are imported on first use.
"""

from __future__ import annotations

import json
import re
from datetime import datetime, timezone
from hashlib import sha256

from app.core.config import settings
from app.core.migrations import ensure_schema_objects, legacy_imported, mark_legacy_imported
from app.core.workspace_store import transaction

VALID_SESSION_ID = re.compile(r"^[a-zA-Z0-9_-]{1,100}$")


def session_key(owner: str, session_id: str) -> str:
    if not VALID_SESSION_ID.fullmatch(session_id):
        raise ValueError(
            "Session ID can contain only letters, numbers, hyphens, and underscores."
        )
    return session_prefix(owner) + session_id


def session_prefix(owner: str) -> str:
    return f"chat:{sha256(owner.encode()).hexdigest()}:"


def owner_key(owner: str) -> str:
    return sha256(owner.encode()).hexdigest()


def _ensure(db) -> None:
    ensure_schema_objects(db, 5, 7)
    if legacy_imported(db, "conversations"):
        return
    rows = db.execute(
        "SELECT state_key, payload FROM workspace_state WHERE state_key LIKE 'chat:%'"
    ).fetchall()
    for key, payload in rows:
        parts = key.split(":", 2)
        if len(parts) != 3:
            continue
        _, owner_hash, session_id = parts
        try:
            messages = json.loads(payload)
        except ValueError:
            continue
        for message in messages or []:
            if not isinstance(message, dict) or "content" not in message:
                continue
            db.execute(
                "INSERT INTO conversation_messages (owner, session_id, role, content, created_at) "
                "VALUES (?, ?, ?, ?, ?)",
                (
                    owner_hash, session_id, message.get("role") or "user",
                    str(message["content"]),
                    message.get("created_at") or datetime.now(timezone.utc).isoformat(),
                ),
            )
    mark_legacy_imported(db, "conversations")


def _postgres_messaging():
    if settings.storage_backend != "postgres":
        return None
    from app.services.messaging_store import PostgresMessagingStore

    return PostgresMessagingStore(settings.postgres_url)


def load_conversation(session_id: str, owner: str) -> list[dict]:
    postgres = _postgres_messaging()
    if postgres is not None:
        return postgres.load_conversation(session_id, owner)
    with transaction() as db:
        _ensure(db)
        rows = db.execute(
            "SELECT role, content, created_at FROM conversation_messages "
            "WHERE owner = ? AND session_id = ? ORDER BY sequence",
            (owner_key(owner), session_id),
        ).fetchall()
    return [
        {"role": role, "content": content, "created_at": created_at}
        for role, content, created_at in rows
    ]


def save_conversation_turn(session_id: str, query: str, answer: str, owner: str) -> None:
    postgres = _postgres_messaging()
    if postgres is not None:
        return postgres.save_conversation_turn(session_id, query, answer, owner)
    session_key(owner, session_id)  # validate before touching the database
    timestamp = datetime.now(timezone.utc).isoformat()
    with transaction() as db:
        _ensure(db)
        db.executemany(
            "INSERT INTO conversation_messages (owner, session_id, role, content, created_at) "
            "VALUES (?, ?, ?, ?, ?)",
            [
                (owner_key(owner), session_id, "user", query, timestamp),
                (owner_key(owner), session_id, "assistant", answer, timestamp),
            ],
        )
        limit = max(2, settings.max_conversation_messages)
        db.execute(
            "DELETE FROM conversation_messages WHERE owner = ? AND session_id = ? "
            "AND sequence NOT IN ("
            "SELECT sequence FROM conversation_messages WHERE owner = ? AND session_id = ? "
            "ORDER BY sequence DESC LIMIT ?)",
            (owner_key(owner), session_id, owner_key(owner), session_id, limit),
        )


def get_recent_conversation_messages(
    session_id: str,
    owner: str,
    limit: int = 4,
) -> list[dict]:
    if limit < 1:
        raise ValueError("Conversation message limit must be at least 1.")
    return load_conversation(session_id, owner)[-limit:]


def format_conversation_history(messages: list[dict]) -> str:
    return "\n".join(
        f"{message['role'].title()}: {message['content']}" for message in messages
    )


def list_conversation_sessions(owner: str) -> list[dict]:
    postgres = _postgres_messaging()
    if postgres is not None:
        return postgres.list_conversation_sessions(owner)
    key = owner_key(owner)
    with transaction() as db:
        _ensure(db)
        rows = db.execute(
            "SELECT session_id, COUNT(*) AS message_count, "
            "(SELECT content FROM conversation_messages t "
            " WHERE t.owner = m.owner AND t.session_id = m.session_id AND t.role = 'user' "
            " ORDER BY sequence LIMIT 1) AS title, "
            "(SELECT content FROM conversation_messages t "
            " WHERE t.owner = m.owner AND t.session_id = m.session_id "
            " ORDER BY sequence DESC LIMIT 1) AS last_message, "
            "(SELECT created_at FROM conversation_messages t "
            " WHERE t.owner = m.owner AND t.session_id = m.session_id "
            " ORDER BY sequence DESC LIMIT 1) AS updated_at "
            "FROM conversation_messages m WHERE owner = ? GROUP BY session_id",
            (key,),
        ).fetchall()
    return sorted(
        (
            {
                "session_id": row[0],
                "title": row[2] or "Untitled conversation",
                "message_count": row[1],
                "last_message": row[3] or "",
                "updated_at": row[4] or "",
            }
            for row in rows
        ),
        key=lambda session: session["updated_at"],
        reverse=True,
    )
