"""Document-job persistence and lease contract for the multi-replica branch.

SQLite delegates to the shipped journal and its per-job OS lock. Postgres uses
row locks plus a session advisory lock. Not wired yet.
"""

from __future__ import annotations

import json
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from typing import Protocol
from uuid import UUID, uuid4

from app.services import document_jobs
from app.services.document_jobs import (
    DocumentJobBusy,
    LEASE_SECONDS,
    MAX_ATTEMPTS,
    StaleDocumentJob,
)


class DocumentJobStore(Protocol):
    def create_job(self, owner: str, kind: str, payload: dict) -> dict: ...
    def get_job(self, identifier: str) -> dict | None: ...
    def list_jobs(self, owner: str, *, admin: bool = False) -> list[dict]: ...
    def claim_job(self, identifier: str, *, retry_failed: bool = False) -> dict | None: ...
    def checkpoint(self, identifier: str, stage: str, *, expected_attempt: int) -> None: ...
    def finish_job(self, identifier: str, result: dict, *, expected_attempt: int) -> bool: ...
    def fail_job(self, identifier: str, message: str, *, expected_attempt: int) -> bool: ...
    def pending_jobs(self, limit: int = 10) -> list[str]: ...
    def operation_lock(self, identifier: str): ...


class SQLiteDocumentJobStore:
    def create_job(self, owner, kind, payload):
        return document_jobs.create_job(owner, kind, payload)

    def get_job(self, identifier):
        return document_jobs.get_job(identifier)

    def list_jobs(self, owner, *, admin=False):
        return document_jobs.list_jobs(owner, admin=admin)

    def claim_job(self, identifier, *, retry_failed=False):
        return document_jobs.claim_job(identifier, retry_failed=retry_failed)

    def checkpoint(self, identifier, stage, *, expected_attempt):
        return document_jobs.checkpoint(identifier, stage, expected_attempt=expected_attempt)

    def finish_job(self, identifier, result, *, expected_attempt):
        return document_jobs.finish_job(identifier, result, expected_attempt=expected_attempt)

    def fail_job(self, identifier, message, *, expected_attempt):
        return document_jobs.fail_job(identifier, message, expected_attempt=expected_attempt)

    def pending_jobs(self, limit=10):
        return document_jobs.pending_jobs(limit)

    def operation_lock(self, identifier):
        return document_jobs.operation_lock(identifier)


class PostgresDocumentJobStore:
    def __init__(self, url: str):
        self.url = url

    def _connect(self):
        try:
            import psycopg
            from psycopg.rows import dict_row
        except ImportError as error:
            raise RuntimeError(
                "psycopg is required for the Postgres document-job store. "
                "Install backend/requirements-scaling.txt."
            ) from error
        return psycopg.connect(self.url, row_factory=dict_row)

    @staticmethod
    def _decode(row):
        if row is None:
            return None
        record = dict(row)
        if isinstance(record.get("payload"), str):
            record["payload"] = json.loads(record["payload"])
        if isinstance(record.get("result"), str):
            record["result"] = json.loads(record["result"])
        return record

    def create_job(self, owner, kind, payload):
        from psycopg.types.json import Jsonb

        identifier = str(uuid4())
        timestamp = datetime.now(timezone.utc)
        with self._connect() as connection:
            connection.execute(
                "INSERT INTO document_jobs "
                "(id, owner, kind, status, stage, payload, created_at, updated_at) "
                "VALUES (%s, %s, %s, 'queued', 'queued', %s, %s, %s)",
                (identifier, owner, kind, Jsonb(payload), timestamp, timestamp),
            )
        return self.get_job(identifier)

    def get_job(self, identifier):
        with self._connect() as connection:
            row = connection.execute(
                "SELECT * FROM document_jobs WHERE id = %s", (identifier,),
            ).fetchone()
        return self._decode(row)

    def list_jobs(self, owner, *, admin=False):
        with self._connect() as connection:
            if admin:
                rows = connection.execute(
                    "SELECT * FROM document_jobs ORDER BY created_at DESC LIMIT 50"
                ).fetchall()
            else:
                rows = connection.execute(
                    "SELECT * FROM document_jobs WHERE owner = %s "
                    "ORDER BY created_at DESC LIMIT 50",
                    (owner,),
                ).fetchall()
        return [document_jobs.public_job(self._decode(row)) for row in rows]

    def claim_job(self, identifier, *, retry_failed=False):
        timestamp = datetime.now(timezone.utc)
        lease = timestamp + timedelta(seconds=LEASE_SECONDS)
        with self._connect() as connection:
            row = self._decode(connection.execute(
                "SELECT * FROM document_jobs WHERE id = %s FOR UPDATE", (identifier,),
            ).fetchone())
            if not row or row["status"] == "completed":
                return None
            if row["status"] == "running" and row["lease_until"] and row["lease_until"] > timestamp:
                return None
            if row["status"] == "failed" and not retry_failed:
                return None
            if not retry_failed and int(row["attempts"]) >= MAX_ATTEMPTS:
                return None
            connection.execute(
                "UPDATE document_jobs SET status = 'running', attempts = attempts + 1, "
                "lease_until = %s, error = NULL, updated_at = %s WHERE id = %s",
                (lease, timestamp, identifier),
            )
        return self.get_job(identifier)

    def checkpoint(self, identifier, stage, *, expected_attempt):
        timestamp = datetime.now(timezone.utc)
        with self._connect() as connection:
            result = connection.execute(
                "UPDATE document_jobs SET stage = %s, updated_at = %s, lease_until = %s "
                "WHERE id = %s AND status = 'running' AND attempts = %s",
                (stage, timestamp, timestamp + timedelta(seconds=LEASE_SECONDS),
                 identifier, expected_attempt),
            )
            if result.rowcount != 1:
                raise StaleDocumentJob("The document operation lease has been replaced.")

    def finish_job(self, identifier, result, *, expected_attempt):
        from psycopg.types.json import Jsonb

        with self._connect() as connection:
            updated = connection.execute(
                "UPDATE document_jobs SET status = 'completed', stage = 'completed', "
                "result = %s, error = NULL, lease_until = NULL, updated_at = %s "
                "WHERE id = %s AND status = 'running' AND attempts = %s",
                (Jsonb(result), datetime.now(timezone.utc), identifier, expected_attempt),
            )
            return updated.rowcount == 1

    def fail_job(self, identifier, message, *, expected_attempt):
        with self._connect() as connection:
            updated = connection.execute(
                "UPDATE document_jobs SET status = 'failed', error = %s, lease_until = NULL, "
                "updated_at = %s WHERE id = %s AND status = 'running' AND attempts = %s",
                (message, datetime.now(timezone.utc), identifier, expected_attempt),
            )
            return updated.rowcount == 1

    def pending_jobs(self, limit=10):
        timestamp = datetime.now(timezone.utc)
        with self._connect() as connection:
            connection.execute(
                "UPDATE document_jobs SET status = 'failed', lease_until = NULL, updated_at = %s, "
                "error = 'Automatic recovery attempts exhausted. Review and explicitly retry the operation.' "
                "WHERE status = 'running' AND lease_until <= %s AND attempts >= %s",
                (timestamp, timestamp, MAX_ATTEMPTS),
            )
            rows = connection.execute(
                "SELECT id FROM document_jobs "
                "WHERE (status = 'queued' OR (status = 'running' AND lease_until <= %s)) "
                "AND attempts < %s ORDER BY created_at LIMIT %s",
                (timestamp, MAX_ATTEMPTS, limit),
            ).fetchall()
        return [row["id"] for row in rows]

    @contextmanager
    def operation_lock(self, identifier: str):
        try:
            normalized = str(UUID(identifier))
        except (ValueError, TypeError, AttributeError) as error:
            raise ValueError("Document operation id must be a UUID") from error
        try:
            import psycopg
        except ImportError as error:
            raise RuntimeError(
                "psycopg is required for the Postgres document-job store."
            ) from error
        connection = psycopg.connect(self.url)
        try:
            acquired = connection.execute(
                "SELECT pg_try_advisory_lock(hashtextextended(%s, 0))", (normalized,),
            ).fetchone()[0]
            if not acquired:
                raise DocumentJobBusy("Document operation is already running.")
            try:
                yield
            finally:
                connection.execute(
                    "SELECT pg_advisory_unlock(hashtextextended(%s, 0))", (normalized,),
                )
                connection.commit()
        finally:
            connection.close()
