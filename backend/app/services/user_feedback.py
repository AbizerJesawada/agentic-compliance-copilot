"""Answer feedback stored per row instead of a single shared JSON blob."""

from __future__ import annotations

from datetime import datetime, timezone
from uuid import uuid4

from app.core.config import settings
from app.core.migrations import ensure_schema_objects, legacy_imported, mark_legacy_imported
from app.core.workspace_store import load_state, transaction

FEEDBACK_DATA_DIR = settings.data_dir / "feedback_data"
FEEDBACK_FILE_PATH = FEEDBACK_DATA_DIR / "answer_feedback.json"

COLUMNS = ("id", "owner", "session_id", "query", "helpful", "comment", "created_at")


def _ensure(db) -> None:
    ensure_schema_objects(db, 6, 7)
    if legacy_imported(db, "feedback"):
        return
    for entry in load_state(db, "feedback", FEEDBACK_FILE_PATH):
        if not entry.get("id"):
            continue
        db.execute(
            f"INSERT OR IGNORE INTO answer_feedback ({', '.join(COLUMNS)}) "
            f"VALUES ({', '.join('?' * len(COLUMNS))})",
            (
                entry["id"], entry.get("owner") or "legacy", entry.get("session_id"),
                entry.get("query") or "", 1 if entry.get("helpful") else 0,
                entry.get("comment"),
                entry.get("created_at") or datetime.now(timezone.utc).isoformat(),
            ),
        )
    mark_legacy_imported(db, "feedback")


def _postgres_messaging():
    if settings.storage_backend != "postgres":
        return None
    from app.services.messaging_store import PostgresMessagingStore

    return PostgresMessagingStore(settings.postgres_url)


def save_answer_feedback(
    session_id: str | None,
    query: str,
    helpful: bool,
    owner: str,
    comment: str | None = None,
) -> dict:
    postgres = _postgres_messaging()
    if postgres is not None:
        return postgres.save_answer_feedback(session_id, query, helpful, owner, comment)
    entry = {
        "id": str(uuid4()),
        "owner": owner,
        "session_id": session_id,
        "query": query,
        "helpful": bool(helpful),
        "comment": comment,
        "created_at": datetime.now(timezone.utc).isoformat(),
    }
    with transaction() as db:
        _ensure(db)
        db.execute(
            f"INSERT INTO answer_feedback ({', '.join(COLUMNS)}) "
            f"VALUES ({', '.join('?' * len(COLUMNS))})",
            (
                entry["id"], entry["owner"], entry["session_id"], entry["query"],
                1 if entry["helpful"] else 0, entry["comment"], entry["created_at"],
            ),
        )
    return entry


def list_answer_feedback(
    owner: str,
    helpful: bool | None = None,
    include_legacy: bool = False,
) -> list[dict]:
    postgres = _postgres_messaging()
    if postgres is not None:
        return postgres.list_answer_feedback(owner, helpful, include_legacy)
    with transaction() as db:
        _ensure(db)
        sql = f"SELECT {', '.join(COLUMNS)} FROM answer_feedback WHERE (owner = ?"
        parameters: list[object] = [owner]
        if include_legacy:
            sql += " OR owner = 'legacy'"
        sql += ")"
        if helpful is not None:
            sql += " AND helpful = ?"
            parameters.append(1 if helpful else 0)
        sql += " ORDER BY created_at DESC"
        rows = db.execute(sql, tuple(parameters)).fetchall()
    return [
        {
            "id": row[0], "owner": row[1], "session_id": row[2], "query": row[3],
            "helpful": bool(row[4]), "comment": row[5], "created_at": row[6],
        }
        for row in rows
    ]
