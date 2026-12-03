"""Append-only audit trail stored in normalized SQLite rows."""

from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path
from uuid import uuid4

from app.core.migrations import legacy_imported, mark_legacy_imported
from app.core.workspace_store import load_state, table_exists, transaction

AUDIT_DIR = Path("audit_data")
AUDIT_FILE = AUDIT_DIR / "audit_log.json"


def _migrate_legacy_table(db) -> None:
    columns = {row[1] for row in db.execute("PRAGMA table_info(audit_events)")}
    if "payload" not in columns:
        return
    rows = db.execute("SELECT payload FROM audit_events ORDER BY sequence").fetchall()
    db.execute("ALTER TABLE audit_events RENAME TO audit_events_legacy")
    db.execute(
        "CREATE TABLE audit_events ("
        "sequence INTEGER PRIMARY KEY AUTOINCREMENT, "
        "id TEXT NOT NULL UNIQUE, timestamp TEXT NOT NULL, action TEXT NOT NULL, "
        "username TEXT NOT NULL, details TEXT NOT NULL)"
    )
    for (payload,) in rows:
        try:
            entry = json.loads(payload)
        except (TypeError, ValueError):
            continue
        db.execute(
            "INSERT OR IGNORE INTO audit_events (id, timestamp, action, username, details) "
            "VALUES (?, ?, ?, ?, ?)",
            (
                entry.get("id", str(uuid4())),
                entry.get("timestamp", datetime.now(timezone.utc).isoformat()),
                entry.get("action", "unknown"),
                entry.get("username", "unknown"),
                json.dumps(entry.get("details") or {}, ensure_ascii=False),
            ),
        )
    db.execute("DROP TABLE audit_events_legacy")


def prepare_audit(db) -> None:
    if not table_exists(db, "audit_events"):
        db.execute(
            "CREATE TABLE audit_events ("
            "sequence INTEGER PRIMARY KEY AUTOINCREMENT, "
            "id TEXT NOT NULL UNIQUE, timestamp TEXT NOT NULL, action TEXT NOT NULL, "
            "username TEXT NOT NULL, details TEXT NOT NULL)"
        )
    _migrate_legacy_table(db)
    if legacy_imported(db, "audit"):
        return
    if AUDIT_FILE.is_file():
        for entry in load_state(db, "audit", AUDIT_FILE):
            db.execute(
                "INSERT OR IGNORE INTO audit_events (id, timestamp, action, username, details) "
                "VALUES (?, ?, ?, ?, ?)",
                (
                    entry.get("id", str(uuid4())),
                    entry.get("timestamp", datetime.now(timezone.utc).isoformat()),
                    entry.get("action", "unknown"),
                    entry.get("username", "unknown"),
                    json.dumps(entry.get("details") or {}, ensure_ascii=False),
                ),
            )
    mark_legacy_imported(db, "audit")


def log_action(action: str, username: str, details: dict | None = None) -> dict:
    with transaction() as db:
        return append_audit(db, action, username, details)


def append_audit(db, action: str, username: str, details: dict | None = None) -> dict:
    entry = {
        "id": str(uuid4()),
        "timestamp": datetime.now(timezone.utc).isoformat(),
        "action": action,
        "username": username,
        "details": details or {},
    }
    prepare_audit(db)
    db.execute(
        "INSERT INTO audit_events (id, timestamp, action, username, details) "
        "VALUES (?, ?, ?, ?, ?)",
        (
            entry["id"], entry["timestamp"], entry["action"], entry["username"],
            json.dumps(entry["details"], ensure_ascii=False),
        ),
    )
    return entry


def list_audit_entries(limit: int = 100) -> list[dict]:
    with transaction() as db:
        prepare_audit(db)
        rows = db.execute(
            "SELECT id, timestamp, action, username, details FROM audit_events "
            "ORDER BY sequence DESC LIMIT ?",
            (max(0, limit),),
        ).fetchall()
        return [
            {
                "id": row[0], "timestamp": row[1], "action": row[2],
                "username": row[3], "details": json.loads(row[4]),
            }
            for row in rows
        ]


def count_audit_entries() -> int:
    with transaction() as db:
        prepare_audit(db)
        return db.execute("SELECT COUNT(*) FROM audit_events").fetchone()[0]
