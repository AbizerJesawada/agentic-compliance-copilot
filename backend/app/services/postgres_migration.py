"""One-shot relational backfill from the shipped SQLite workspace to Postgres.

The migration is intentionally narrow: it copies relational state and audit,
preserves identifiers and timestamps, verifies per-table checksums, and refuses
to commit on any mismatch. It does not copy sessions, files or search indexes.
"""

from __future__ import annotations

import hashlib
import json
import sqlite3
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from app.core.config import settings

CORE_SCHEMA = (
    Path(__file__).resolve().parents[3]
    / "deploy" / "scaling" / "postgres" / "core.sql"
)


@dataclass(frozen=True)
class TableSpec:
    name: str
    columns: tuple[str, ...]
    key: tuple[str, ...]
    timestamps: tuple[str, ...] = ()
    dates: tuple[str, ...] = ()
    json_columns: tuple[str, ...] = ()
    booleans: tuple[str, ...] = ()
    sequence: str | None = None


SPECS: dict[str, TableSpec] = {
    "users": TableSpec(
        "users", ("username", "role", "password_hash"), ("username",),
    ),
    "documents": TableSpec(
        "documents",
        (
            "id", "owner", "original_filename", "saved_filename", "file_path",
            "extracted_text_path", "chunks_path", "size_bytes", "character_count",
            "status", "version", "created_at", "superseded_by",
        ),
        ("id",),
        timestamps=("created_at",),
    ),
    "control_reviews": TableSpec(
        "control_reviews",
        (
            "id", "control_name", "evidence", "recommendation", "status",
            "discovered_from_query", "created_at", "reviewed_at", "reviewer",
            "review_note", "source",
        ),
        ("id",),
        timestamps=("created_at", "reviewed_at"),
        json_columns=("source",),
    ),
    "obligation_reports": TableSpec(
        "obligation_reports",
        (
            "id", "owner", "created_at", "status", "document_count",
            "obligation_count", "conflict_count", "high_priority_test_count",
            "data", "reviewer", "reviewed_at", "note",
        ),
        ("id",),
        timestamps=("created_at", "reviewed_at"),
        json_columns=("data",),
    ),
    "conversation_messages": TableSpec(
        "conversation_messages",
        ("sequence", "owner", "session_id", "role", "content", "created_at"),
        ("sequence",),
        timestamps=("created_at",),
        sequence="sequence",
    ),
    "impact_reports": TableSpec(
        "impact_reports",
        (
            "id", "owner", "created_at", "status", "data", "reviewer",
            "reviewed_at", "note",
        ),
        ("id",),
        timestamps=("created_at", "reviewed_at"),
        json_columns=("data",),
    ),
    "evidence_investigations": TableSpec(
        "evidence_investigations",
        (
            "id", "owner", "created_at", "claim", "finding", "data",
            "decision", "reviewer", "reviewed_at", "note",
        ),
        ("id",),
        timestamps=("created_at", "reviewed_at"),
        json_columns=("data",),
    ),
    "control_monitors": TableSpec(
        "control_monitors",
        ("id", "control_name", "baseline_id", "impact_id", "max_age_days", "created_at"),
        ("id",),
        timestamps=("created_at",),
    ),
    "control_remediations": TableSpec(
        "control_remediations",
        (
            "id", "monitor_id", "opened_at", "plan", "due_on", "verification_id",
            "closed_at", "note", "reviewer",
        ),
        ("id",),
        timestamps=("opened_at", "closed_at"),
        dates=("due_on",),
    ),
    "monitor_alerts": TableSpec(
        "monitor_alerts",
        ("monitor_id", "subject", "kind", "opened", "resolved"),
        ("monitor_id", "subject", "kind"),
        timestamps=("opened", "resolved"),
    ),
    "answer_feedback": TableSpec(
        "answer_feedback",
        ("id", "owner", "session_id", "query", "helpful", "comment", "created_at"),
        ("id",),
        timestamps=("created_at",),
        booleans=("helpful",),
    ),
    "assurance_records": TableSpec(
        "assurance_records",
        ("id", "kind", "owner", "created_at", "updated_at", "revision", "data"),
        ("id",),
        timestamps=("created_at", "updated_at"),
        json_columns=("data",),
    ),
    "assurance_events": TableSpec(
        "assurance_events",
        (
            "sequence", "record_id", "kind", "owner", "recorded_at", "revision",
            "action", "actor", "data",
        ),
        ("sequence",),
        timestamps=("recorded_at",),
        json_columns=("data",),
        sequence="sequence",
    ),
    "agent_runs": TableSpec(
        "agent_runs",
        (
            "id", "owner", "created_at", "goal", "verdict", "sufficiency",
            "requires_review", "steps", "termination", "elapsed_ms", "status",
            "reviewer", "reviewed_at", "note", "data",
        ),
        ("id",),
        timestamps=("created_at", "reviewed_at"),
        json_columns=("data",),
        booleans=("requires_review",),
    ),
    "risk_reports": TableSpec(
        "risk_reports",
        ("id", "owner", "analyzed_at", "data"),
        ("id",),
        timestamps=("analyzed_at",),
        json_columns=("data",),
    ),
    "document_jobs": TableSpec(
        "document_jobs",
        (
            "id", "owner", "kind", "status", "stage", "payload", "result",
            "error", "attempts", "lease_until", "created_at", "updated_at",
        ),
        ("id",),
        timestamps=("lease_until", "created_at", "updated_at"),
        json_columns=("payload", "result"),
    ),
    "audit_events": TableSpec(
        "audit_events",
        ("sequence", "id", "timestamp", "action", "username", "details"),
        ("sequence",),
        timestamps=("timestamp",),
        json_columns=("details",),
        sequence="sequence",
    ),
}


def _quote(identifier: str) -> str:
    return '"' + identifier.replace('"', '""') + '"'


def _as_datetime(value: Any) -> datetime | None:
    if value is None:
        return None
    if isinstance(value, datetime):
        result = value
    else:
        text = str(value).strip()
        if text.endswith("Z"):
            text = text[:-1] + "+00:00"
        result = datetime.fromisoformat(text)
    if result.tzinfo is None:
        result = result.replace(tzinfo=timezone.utc)
    return result.astimezone(timezone.utc)


def _as_date(value: Any):
    from datetime import date

    if value is None:
        return None
    if isinstance(value, date) and not isinstance(value, datetime):
        return value
    if isinstance(value, datetime):
        return value.date()
    return date.fromisoformat(str(value).strip()[:10])


def _canonical(spec: TableSpec, row: dict) -> dict:
    result: dict[str, Any] = {}
    for column in spec.columns:
        value = row[column]
        if column in spec.timestamps:
            value = None if value is None else _as_datetime(value).isoformat()
        elif column in spec.dates:
            value = None if value is None else _as_date(value).isoformat()
        elif column in spec.json_columns:
            if value is not None and isinstance(value, str):
                value = json.loads(value)
            value = None if value is None else json.dumps(
                value, sort_keys=True, separators=(",", ":"), ensure_ascii=False,
            )
        elif column in spec.booleans:
            value = bool(value)
        result[column] = value
    return result


def _fingerprint(spec: TableSpec, rows: list[dict]) -> dict:
    canonical = sorted(
        (_canonical(spec, row) for row in rows),
        key=lambda row: tuple(str(row[column]) for column in spec.key),
    )
    digest = hashlib.sha256()
    for row in canonical:
        digest.update(json.dumps(
            row, sort_keys=True, separators=(",", ":"), ensure_ascii=False,
        ).encode("utf-8"))
        digest.update(b"\n")
    return {"rows": len(canonical), "sha256": digest.hexdigest()}


def _table_exists(connection: sqlite3.Connection, name: str) -> bool:
    return connection.execute(
        "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ?", (name,),
    ).fetchone() is not None


def _source_table_rows(connection: sqlite3.Connection, spec: TableSpec) -> list[dict]:
    if not _table_exists(connection, spec.name):
        return []
    columns = ", ".join(_quote(column) for column in spec.columns)
    order = ", ".join(_quote(column) for column in spec.key)
    rows = connection.execute(
        f"SELECT {columns} FROM {_quote(spec.name)} ORDER BY {order}"
    ).fetchall()
    return [dict(zip(spec.columns, row)) for row in rows]


def _source_users(users_file: Path) -> list[dict]:
    if not users_file.is_file():
        return []
    payload = json.loads(users_file.read_text(encoding="utf-8"))
    if not isinstance(payload, list):
        raise ValueError("users.json must contain a JSON array.")
    return [
        {
            "username": user["username"],
            "role": user["role"],
            "password_hash": user.get("password_hash", ""),
        }
        for user in sorted(payload, key=lambda user: user["username"])
    ]


def _source_risk_reports(connection: sqlite3.Connection) -> list[dict]:
    if not _table_exists(connection, "workspace_state"):
        return []
    row = connection.execute(
        "SELECT payload FROM workspace_state WHERE state_key = 'risk_reports'"
    ).fetchone()
    if row is None:
        return []
    reports = json.loads(row[0])
    migrated = []
    for report in reports:
        identifier = report.get("id")
        owner = report.get("owner")
        if not identifier or not owner:
            raise ValueError("A stored risk report is missing its id or owner.")
        data = {
            key: value for key, value in report.items()
            if key not in {"id", "owner", "analyzed_at"}
        }
        migrated.append({
            "id": identifier,
            "owner": owner,
            "analyzed_at": report.get("analyzed_at") or datetime.now(timezone.utc).isoformat(),
            "data": data,
        })
    return sorted(migrated, key=lambda report: report["id"])


def _read_source(connection: sqlite3.Connection, users_file: Path, name: str) -> list[dict]:
    if name == "users":
        return _source_users(users_file)
    if name == "risk_reports":
        return _source_risk_reports(connection)
    return _source_table_rows(connection, SPECS[name])


def _target_rows(connection, spec: TableSpec) -> list[dict]:
    columns = ", ".join(_quote(column) for column in spec.columns)
    order = ", ".join(_quote(column) for column in spec.key)
    rows = connection.execute(
        f"SELECT {columns} FROM {_quote(spec.name)} ORDER BY {order}"
    ).fetchall()
    return [dict(zip(spec.columns, row)) for row in rows]


def _target_values(spec: TableSpec, row: dict):
    from psycopg.types.json import Jsonb

    values = []
    for column in spec.columns:
        value = row[column]
        if column in spec.timestamps:
            value = _as_datetime(value)
        elif column in spec.dates:
            value = _as_date(value)
        elif column in spec.json_columns:
            if isinstance(value, str):
                value = json.loads(value)
            value = None if value is None else Jsonb(value)
        elif column in spec.booleans:
            value = bool(value)
        values.append(value)
    return tuple(values)


def _insert(connection, spec: TableSpec, rows: list[dict]) -> None:
    if not rows:
        return
    columns = ", ".join(_quote(column) for column in spec.columns)
    placeholders = ", ".join(["%s"] * len(spec.columns))
    statement = (
        f"INSERT INTO {_quote(spec.name)} ({columns}) VALUES ({placeholders})"
    )
    for row in rows:
        connection.execute(statement, _target_values(spec, row))


def _reset_sequence(connection, spec: TableSpec) -> None:
    if spec.sequence is None:
        return
    connection.execute(
        f"SELECT setval(pg_get_serial_sequence('{spec.name}', '{spec.sequence}'), "
        f"COALESCE((SELECT MAX({_quote(spec.sequence)}) FROM {_quote(spec.name)}), 1), "
        f"(SELECT COUNT(*) > 0 FROM {_quote(spec.name)}))"
    )


def _ensure_target_schema(connection) -> None:
    connection.execute(CORE_SCHEMA.read_text(encoding="utf-8"))
    connection.execute(
        "CREATE TABLE IF NOT EXISTS users ("
        "username TEXT PRIMARY KEY, role TEXT NOT NULL, password_hash TEXT NOT NULL)"
    )
    connection.execute(
        "CREATE TABLE IF NOT EXISTS auth_sessions ("
        "session_hash TEXT PRIMARY KEY, username TEXT NOT NULL, role TEXT NOT NULL, "
        "expires_at DOUBLE PRECISION NOT NULL)"
    )
    connection.execute(
        "CREATE INDEX IF NOT EXISTS auth_sessions_username ON auth_sessions (username)"
    )
    connection.execute(
        "CREATE INDEX IF NOT EXISTS auth_sessions_expiry ON auth_sessions (expires_at)"
    )


def migrate_relational_state(
    *,
    postgres_url: str,
    source_database: Path | None = None,
    users_file: Path | None = None,
) -> dict:
    """Copy relational state and verify checksums before committing."""
    source_path = Path(source_database or settings.database_path)
    users_path = Path(users_file or settings.users_file)
    if not source_path.is_file():
        raise FileNotFoundError(f"SQLite workspace not found: {source_path}")

    source = sqlite3.connect(source_path)
    source.execute("PRAGMA query_only = ON")
    try:
        source_rows = {
            name: _read_source(source, users_path, name) for name in SPECS
        }
    finally:
        source.close()

    import psycopg

    with psycopg.connect(postgres_url) as connection:
        _ensure_target_schema(connection)
        names = ", ".join(_quote(name) for name in SPECS)
        connection.execute(
            f"TRUNCATE {names}, {_quote('auth_sessions')} RESTART IDENTITY"
        )
        for name, spec in SPECS.items():
            _insert(connection, spec, source_rows[name])
            _reset_sequence(connection, spec)

        source_report = {
            name: _fingerprint(spec, source_rows[name]) for name, spec in SPECS.items()
        }
        target_report = {
            name: _fingerprint(spec, _target_rows(connection, spec))
            for name, spec in SPECS.items()
        }
        if source_report != target_report:
            mismatch = {
                name: {"source": source_report[name], "target": target_report[name]}
                for name in SPECS if source_report[name] != target_report[name]
            }
            raise RuntimeError(f"Postgres migration checksum mismatch: {mismatch}")
    return {
        "tables": target_report,
        "sessions_revoked": True,
        "search_rebuild_required": True,
        "files_migration_required": True,
    }
