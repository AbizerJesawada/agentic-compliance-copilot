"""Durable, owner-scoped document operation journal.

Files, SQLite and Chroma cannot commit together. Journal intent first, make
steps idempotent, and retain failed work for explicit retry/reconciliation.
Leases prevent an API request and the worker executing the same job together.
"""
from __future__ import annotations

import json
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from uuid import UUID, uuid4

from app.core import workspace_store
from app.core.config import settings

from app.core.workspace_store import transaction

LEASE_SECONDS = 600
MAX_ATTEMPTS = 3


def _postgres_jobs():
    if settings.storage_backend != "postgres":
        return None
    from app.services.document_job_store import PostgresDocumentJobStore

    return PostgresDocumentJobStore(settings.postgres_url)


class StaleDocumentJob(RuntimeError):
    """A reclaimed job must not accept writes from the previous lease owner."""


class DocumentJobBusy(RuntimeError):
    """Another process still holds this operation's physical-write lock."""


@contextmanager
def operation_lock(identifier: str):
    """Hold a crash-released SQLite OS lock across the complete operation.

    Unlike a timestamp lease, this cannot expire while a slow parser/indexer is
    still writing. Each UUID has its own tiny lock database so unrelated jobs
    and the workspace-state database remain available. Files are intentionally
    retained: unlinking a lock file can split waiters onto different inodes.
    """
    postgres = _postgres_jobs()
    if postgres is not None:
        with postgres.operation_lock(identifier):
            yield
        return
    try:
        normalized = str(UUID(identifier))
    except (ValueError, TypeError, AttributeError) as error:
        raise ValueError("Document operation id must be a UUID") from error
    directory = workspace_store.DATABASE_PATH.parent / "job_locks"
    directory.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(directory / f"{normalized}.sqlite3", timeout=0.1)
    try:
        try:
            db.execute("BEGIN IMMEDIATE")
        except sqlite3.OperationalError as error:
            if "locked" in str(error).lower() or "busy" in str(error).lower():
                raise DocumentJobBusy("Document operation is already running.") from error
            raise
        yield
    finally:
        try:
            db.rollback()
        finally:
            db.close()


def now() -> str:
    return datetime.now(timezone.utc).isoformat()


def ensure_jobs(db):
    db.execute("CREATE TABLE IF NOT EXISTS document_jobs ("
               "id TEXT PRIMARY KEY, owner TEXT NOT NULL, kind TEXT NOT NULL, "
               "status TEXT NOT NULL, stage TEXT NOT NULL, payload TEXT NOT NULL, "
               "result TEXT, error TEXT, attempts INTEGER NOT NULL DEFAULT 0, "
               "lease_until TEXT, created_at TEXT NOT NULL, updated_at TEXT NOT NULL)")
    db.execute("CREATE INDEX IF NOT EXISTS document_jobs_pending ON document_jobs(status, created_at)")
    db.execute("CREATE INDEX IF NOT EXISTS document_jobs_owner ON document_jobs(owner, created_at)")


def _decode(row):
    if row is None:
        return None
    columns = ("id", "owner", "kind", "status", "stage", "payload", "result", "error",
               "attempts", "lease_until", "created_at", "updated_at")
    record = dict(zip(columns, row))
    record["payload"] = json.loads(record["payload"])
    record["result"] = json.loads(record["result"]) if record["result"] else None
    return record


def create_job(owner: str, kind: str, payload: dict) -> dict:
    postgres = _postgres_jobs()
    if postgres is not None:
        return postgres.create_job(owner, kind, payload)
    identifier, timestamp = str(uuid4()), now()
    with transaction() as db:
        ensure_jobs(db)
        db.execute("INSERT INTO document_jobs (id,owner,kind,status,stage,payload,created_at,updated_at) "
                   "VALUES (?,?,?,'queued','queued',?,?,?)",
                   (identifier, owner, kind, json.dumps(payload), timestamp, timestamp))
    return get_job(identifier)


def get_job(identifier: str) -> dict | None:
    postgres = _postgres_jobs()
    if postgres is not None:
        return postgres.get_job(identifier)
    with transaction() as db:
        ensure_jobs(db)
        return _decode(db.execute("SELECT * FROM document_jobs WHERE id=?", (identifier,)).fetchone())


def list_jobs(owner: str, *, admin: bool = False) -> list[dict]:
    postgres = _postgres_jobs()
    if postgres is not None:
        return postgres.list_jobs(owner, admin=admin)
    with transaction() as db:
        ensure_jobs(db)
        if admin:
            rows = db.execute("SELECT * FROM document_jobs ORDER BY created_at DESC LIMIT 50").fetchall()
        else:
            rows = db.execute("SELECT * FROM document_jobs WHERE owner=? ORDER BY created_at DESC LIMIT 50", (owner,)).fetchall()
        return [public_job(_decode(row)) for row in rows]


def public_job(job: dict) -> dict:
    # The journal payload includes filesystem locations, not a public contract.
    return {key: job[key] for key in ("id", "owner", "kind", "status", "stage", "result", "error",
                                     "attempts", "created_at", "updated_at")}


def claim_job(identifier: str, *, retry_failed=False) -> dict | None:
    postgres = _postgres_jobs()
    if postgres is not None:
        return postgres.claim_job(identifier, retry_failed=retry_failed)
    timestamp = now()
    lease = (datetime.now(timezone.utc) + timedelta(seconds=LEASE_SECONDS)).isoformat()
    with transaction() as db:
        ensure_jobs(db)
        row = _decode(db.execute("SELECT * FROM document_jobs WHERE id=?", (identifier,)).fetchone())
        if not row or row["status"] == "completed":
            return None
        if row["status"] == "running" and row["lease_until"] and row["lease_until"] > timestamp:
            return None
        if row["status"] == "failed" and not retry_failed:
            return None
        if not retry_failed and row["attempts"] >= MAX_ATTEMPTS:
            return None
        db.execute("UPDATE document_jobs SET status='running', attempts=attempts+1, lease_until=?, "
                   "error=NULL, updated_at=? WHERE id=?", (lease, timestamp, identifier))
    return get_job(identifier)


def checkpoint(identifier: str, stage: str, *, expected_attempt: int):
    postgres = _postgres_jobs()
    if postgres is not None:
        return postgres.checkpoint(identifier, stage, expected_attempt=expected_attempt)
    with transaction() as db:
        ensure_jobs(db)
        result = db.execute(
            "UPDATE document_jobs SET stage=?, updated_at=?, lease_until=? "
            "WHERE id=? AND status='running' AND attempts=?",
            (stage, now(), (datetime.now(timezone.utc) + timedelta(seconds=LEASE_SECONDS)).isoformat(),
             identifier, expected_attempt),
        )
        if result.rowcount != 1:
            raise StaleDocumentJob("The document operation lease has been replaced.")


def finish_job(identifier: str, result: dict, *, expected_attempt: int) -> bool:
    postgres = _postgres_jobs()
    if postgres is not None:
        return postgres.finish_job(identifier, result, expected_attempt=expected_attempt)
    with transaction() as db:
        ensure_jobs(db)
        updated = db.execute(
            "UPDATE document_jobs SET status='completed', stage='completed', result=?, error=NULL, "
            "lease_until=NULL, updated_at=? WHERE id=? AND status='running' AND attempts=?",
            (json.dumps(result), now(), identifier, expected_attempt),
        )
        return updated.rowcount == 1


def fail_job(identifier: str, message: str, *, expected_attempt: int) -> bool:
    postgres = _postgres_jobs()
    if postgres is not None:
        return postgres.fail_job(identifier, message, expected_attempt=expected_attempt)
    with transaction() as db:
        ensure_jobs(db)
        updated = db.execute(
            "UPDATE document_jobs SET status='failed', error=?, lease_until=NULL, updated_at=? "
            "WHERE id=? AND status='running' AND attempts=?",
            (message, now(), identifier, expected_attempt),
        )
        return updated.rowcount == 1


def pending_jobs(limit=10) -> list[str]:
    postgres = _postgres_jobs()
    if postgres is not None:
        return postgres.pending_jobs(limit)
    with transaction() as db:
        ensure_jobs(db)
        timestamp = now()
        db.execute(
            "UPDATE document_jobs SET status='failed', lease_until=NULL, updated_at=?, "
            "error='Automatic recovery attempts exhausted. Review and explicitly retry the operation.' "
            "WHERE status='running' AND lease_until<=? AND attempts>=?",
            (timestamp, timestamp, MAX_ATTEMPTS),
        )
        return [row[0] for row in db.execute(
            "SELECT id FROM document_jobs WHERE (status='queued' OR (status='running' AND lease_until<=?)) "
            "AND attempts<? ORDER BY created_at LIMIT ?", (now(), MAX_ATTEMPTS, limit))]
