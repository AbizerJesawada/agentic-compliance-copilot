"""SQLite workspace storage.

The original prototype stored most entities as JSON blobs in ``workspace_state``.
That remains for backwards compatibility and for a small number of aggregate
records, while newer workflows use normalized tables. Every connection enables
WAL, foreign keys, and a busy timeout so concurrent reviewer actions do not
silently fail.
"""

from __future__ import annotations

import json
import sqlite3
from contextlib import contextmanager
from pathlib import Path

from app.core.config import settings

# Tests patch this module-level value. New code should use settings.database_path.
DATABASE_PATH = settings.database_path
SCHEMA_VERSION = 2


@contextmanager
def transaction():
    if (DATABASE_PATH.parent / ".restore-access-pending").exists():
        raise RuntimeError("Restored workspace access reset is incomplete; keep writers stopped and run the operator access reset.")
    DATABASE_PATH.parent.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(DATABASE_PATH, timeout=15)
    try:
        db.execute("PRAGMA journal_mode=WAL")
        db.execute("PRAGMA synchronous=NORMAL")
        db.execute("PRAGMA foreign_keys=ON")
        db.execute("PRAGMA busy_timeout=15000")
        with db:
            db.execute("BEGIN IMMEDIATE")
            db.execute(
                "CREATE TABLE IF NOT EXISTS workspace_state ("
                "state_key TEXT PRIMARY KEY, payload TEXT NOT NULL)"
            )
            db.execute(
                "CREATE TABLE IF NOT EXISTS schema_migrations ("
                "version INTEGER PRIMARY KEY, applied_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP)"
            )
            yield db
    finally:
        db.close()


def initialize_database() -> list[int]:
    """Create the base schema and apply pending migrations."""
    from app.core.migrations import apply_migrations

    with transaction() as db:
        return apply_migrations(db)


def load_state(db, key: str, legacy_file: Path | None = None) -> list[dict]:
    row = db.execute(
        "SELECT payload FROM workspace_state WHERE state_key = ?", (key,),
    ).fetchone()
    if row is not None:
        return json.loads(row[0])
    if legacy_file is not None and legacy_file.is_file():
        entries = json.loads(legacy_file.read_text(encoding="utf-8"))
        if not isinstance(entries, list):
            raise ValueError(f"Legacy {key} data must be a JSON array.")
        save_state(db, key, entries)
        return entries
    return []


def save_state(db, key: str, entries: list[dict]) -> None:
    db.execute(
        "INSERT INTO workspace_state (state_key, payload) VALUES (?, ?) "
        "ON CONFLICT(state_key) DO UPDATE SET payload = excluded.payload",
        (key, json.dumps(entries, ensure_ascii=False)),
    )


def table_exists(db, name: str) -> bool:
    return db.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (name,)
    ).fetchone() is not None
