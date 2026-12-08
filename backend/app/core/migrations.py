"""Versioned schema migrations.

Migrations are idempotent and safe to run on an existing workspace. They are
applied once at startup and recorded in ``schema_migrations``; individual
services still call ``ensure_*`` helpers so that tests using a fresh temporary
database work without booting the whole application.

Legacy JSON/workspace_state payloads are imported lazily by the owning service
the first time its table is used, which keeps upgrades lossless.
"""

from __future__ import annotations

import sqlite3

DOCUMENTS_DDL = """
CREATE TABLE IF NOT EXISTS documents (
    id TEXT PRIMARY KEY,
    owner TEXT NOT NULL,
    original_filename TEXT NOT NULL,
    saved_filename TEXT,
    file_path TEXT NOT NULL,
    extracted_text_path TEXT NOT NULL,
    chunks_path TEXT,
    size_bytes INTEGER NOT NULL DEFAULT 0,
    character_count INTEGER NOT NULL DEFAULT 0,
    status TEXT NOT NULL DEFAULT 'uploaded',
    version INTEGER NOT NULL DEFAULT 1,
    created_at TEXT NOT NULL,
    superseded_by TEXT
)
"""

CONTROL_REVIEWS_DDL = """
CREATE TABLE IF NOT EXISTS control_reviews (
    id TEXT PRIMARY KEY,
    control_name TEXT NOT NULL,
    evidence TEXT NOT NULL,
    recommendation TEXT,
    status TEXT NOT NULL DEFAULT 'pending_review',
    discovered_from_query TEXT,
    created_at TEXT NOT NULL,
    reviewed_at TEXT,
    reviewer TEXT,
    review_note TEXT,
    source TEXT
)
"""

CONVERSATION_MESSAGES_DDL = """
CREATE TABLE IF NOT EXISTS conversation_messages (
    sequence INTEGER PRIMARY KEY AUTOINCREMENT,
    owner TEXT NOT NULL,
    session_id TEXT NOT NULL,
    role TEXT NOT NULL,
    content TEXT NOT NULL,
    created_at TEXT NOT NULL
)
"""

FEEDBACK_DDL = """
CREATE TABLE IF NOT EXISTS answer_feedback (
    id TEXT PRIMARY KEY,
    owner TEXT NOT NULL,
    session_id TEXT,
    query TEXT NOT NULL,
    helpful INTEGER NOT NULL,
    comment TEXT,
    created_at TEXT NOT NULL
)
"""

INDEX_STATEMENTS = [
    "CREATE TABLE IF NOT EXISTS legacy_imports ("
    "name TEXT PRIMARY KEY, imported_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP)",
    "CREATE INDEX IF NOT EXISTS documents_owner ON documents(owner, created_at DESC)",
    "CREATE INDEX IF NOT EXISTS documents_filename ON documents(owner, original_filename, version DESC)",
    "CREATE INDEX IF NOT EXISTS control_reviews_status ON control_reviews(status, created_at DESC)",
    "CREATE INDEX IF NOT EXISTS conversation_messages_session "
    "ON conversation_messages(owner, session_id, sequence)",
    "CREATE INDEX IF NOT EXISTS answer_feedback_owner ON answer_feedback(owner, created_at DESC)",
]

MIGRATIONS: dict[int, list[str]] = {
    1: [
        "CREATE TABLE IF NOT EXISTS workspace_state ("
        "state_key TEXT PRIMARY KEY, payload TEXT NOT NULL)",
    ],
    2: [
        "CREATE TABLE IF NOT EXISTS audit_events ("
        "sequence INTEGER PRIMARY KEY AUTOINCREMENT, "
        "id TEXT NOT NULL UNIQUE, timestamp TEXT NOT NULL, action TEXT NOT NULL, "
        "username TEXT NOT NULL, details TEXT NOT NULL)",
        "CREATE INDEX IF NOT EXISTS audit_events_recent "
        "ON audit_events(timestamp DESC, sequence DESC)",
    ],
    3: [DOCUMENTS_DDL],
    4: [CONTROL_REVIEWS_DDL],
    5: [CONVERSATION_MESSAGES_DDL],
    6: [FEEDBACK_DDL],
    7: INDEX_STATEMENTS,
    9: [
        "CREATE TABLE IF NOT EXISTS auth_sessions ("
        "session_hash TEXT PRIMARY KEY, username TEXT NOT NULL, role TEXT NOT NULL, "
        "expires_at REAL NOT NULL)",
        "CREATE INDEX IF NOT EXISTS auth_sessions_expiry ON auth_sessions(expires_at)",
        "CREATE TABLE IF NOT EXISTS rate_limit_events ("
        "id TEXT PRIMARY KEY, bucket TEXT NOT NULL, operation TEXT NOT NULL, at REAL NOT NULL)",
        "CREATE INDEX IF NOT EXISTS rate_limit_bucket ON rate_limit_events(bucket, operation, at)",
        "CREATE INDEX IF NOT EXISTS rate_limit_expiry ON rate_limit_events(at)",
    ],
    8: [
        "CREATE TABLE IF NOT EXISTS agent_runs ("
        "id TEXT PRIMARY KEY, owner TEXT NOT NULL, created_at TEXT NOT NULL, "
        "goal TEXT NOT NULL, verdict TEXT NOT NULL, sufficiency REAL NOT NULL, "
        "requires_review INTEGER NOT NULL, steps INTEGER NOT NULL, "
        "termination TEXT NOT NULL, elapsed_ms REAL NOT NULL, "
        "status TEXT NOT NULL DEFAULT 'pending_review' "
        "CHECK (status IN ('pending_review','accepted','changes_requested')), "
        "reviewer TEXT, reviewed_at TEXT, note TEXT, data TEXT NOT NULL)",
        "CREATE INDEX IF NOT EXISTS agent_runs_recent ON agent_runs(created_at DESC, id)",
        "CREATE INDEX IF NOT EXISTS agent_runs_owner ON agent_runs(owner, created_at DESC)",
    ],
}

LATEST_VERSION = max(MIGRATIONS)


DEPENDENCIES: dict[int, set[int]] = {
    7: {3, 4, 5, 6},
    8: {7},
}


def ensure_schema_objects(db: sqlite3.Connection, *versions: int) -> None:
    """Create the tables for the given migration versions without recording them."""
    required: set[int] = set()
    pending = list(versions)
    while pending:
        version = pending.pop()
        if version in required:
            continue
        required.add(version)
        pending.extend(DEPENDENCIES.get(version, set()))
    for version in sorted(required):
        for statement in MIGRATIONS[version]:
            db.execute(statement)


def legacy_imported(db: sqlite3.Connection, name: str) -> bool:
    ensure_schema_objects(db, 7)
    return db.execute(
        "SELECT 1 FROM legacy_imports WHERE name = ?", (name,)
    ).fetchone() is not None


def mark_legacy_imported(db: sqlite3.Connection, name: str) -> None:
    ensure_schema_objects(db, 7)
    db.execute(
        "INSERT OR IGNORE INTO legacy_imports (name) VALUES (?)", (name,)
    )


def apply_migrations(db: sqlite3.Connection) -> list[int]:
    """Apply every pending migration and return the versions applied."""
    db.execute(
        "CREATE TABLE IF NOT EXISTS schema_migrations ("
        "version INTEGER PRIMARY KEY, applied_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP)"
    )
    applied = {
        row[0] for row in db.execute("SELECT version FROM schema_migrations").fetchall()
    }
    newly_applied: list[int] = []
    for version in sorted(MIGRATIONS):
        if version in applied:
            continue
        for statement in MIGRATIONS[version]:
            db.execute(statement)
        db.execute("INSERT INTO schema_migrations (version) VALUES (?)", (version,))
        newly_applied.append(version)
    return newly_applied
