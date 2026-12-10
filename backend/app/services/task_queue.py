"""Durable Postgres worker queue for the multi-replica branch.

Claims use ``FOR UPDATE SKIP LOCKED`` plus a lease. A worker may ack, nack with
a delay, or extend its lease. This adapter is not wired to the workers yet.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Protocol
from uuid import uuid4


class TaskQueue(Protocol):
    def enqueue(self, queue: str, payload: dict) -> dict: ...
    def claim(self, queue: str, *, lease_seconds: int = 60) -> dict | None: ...
    def ack(self, identifier: str) -> bool: ...
    def nack(self, identifier: str, *, delay_seconds: int = 0, error: str | None = None) -> bool: ...
    def extend(self, identifier: str, *, seconds: int = 60) -> bool: ...


class PostgresTaskQueue:
    def __init__(self, url: str, *, max_attempts: int = 3):
        self.url = url
        self.max_attempts = max_attempts

    def _connect(self):
        try:
            import psycopg
            from psycopg.rows import dict_row
        except ImportError as error:
            raise RuntimeError(
                "psycopg is required for the Postgres task queue. "
                "Install backend/requirements-scaling.txt."
            ) from error
        return psycopg.connect(self.url, row_factory=dict_row)

    def enqueue(self, queue: str, payload: dict) -> dict:
        from psycopg.types.json import Jsonb

        identifier = str(uuid4())
        timestamp = datetime.now(timezone.utc)
        with self._connect() as connection:
            connection.execute(
                "INSERT INTO worker_tasks "
                "(id, queue, payload, status, attempts, available_at, created_at, updated_at) "
                "VALUES (%s, %s, %s, 'queued', 0, %s, %s, %s)",
                (identifier, queue, Jsonb(payload), timestamp, timestamp, timestamp),
            )
        return self.get(identifier)

    def get(self, identifier: str) -> dict | None:
        with self._connect() as connection:
            return connection.execute(
                "SELECT * FROM worker_tasks WHERE id = %s", (identifier,),
            ).fetchone()

    def claim(self, queue: str, *, lease_seconds: int = 60) -> dict | None:
        now = datetime.now(timezone.utc)
        lease = now + timedelta(seconds=lease_seconds)
        with self._connect() as connection:
            row = connection.execute(
                "SELECT * FROM worker_tasks "
                "WHERE queue = %s AND status = 'queued' AND available_at <= %s "
                "ORDER BY available_at, created_at FOR UPDATE SKIP LOCKED LIMIT 1",
                (queue, now),
            ).fetchone()
            if row is None:
                return None
            if int(row["attempts"]) >= self.max_attempts:
                connection.execute(
                    "UPDATE worker_tasks SET status = 'failed', lease_until = NULL, "
                    "last_error = 'Maximum attempts reached.', updated_at = %s WHERE id = %s",
                    (now, row["id"]),
                )
                return None
            connection.execute(
                "UPDATE worker_tasks SET status = 'running', attempts = attempts + 1, "
                "lease_until = %s, updated_at = %s WHERE id = %s",
                (lease, now, row["id"]),
            )
            row = dict(row)
            row.update(status="running", attempts=int(row["attempts"]) + 1,
                       lease_until=lease, updated_at=now)
            return row

    def ack(self, identifier: str) -> bool:
        with self._connect() as connection:
            result = connection.execute(
                "DELETE FROM worker_tasks WHERE id = %s AND status = 'running'",
                (identifier,),
            )
            return result.rowcount == 1

    def nack(self, identifier: str, *, delay_seconds: int = 0, error: str | None = None) -> bool:
        now = datetime.now(timezone.utc)
        with self._connect() as connection:
            result = connection.execute(
                "UPDATE worker_tasks SET status = 'queued', available_at = %s, "
                "lease_until = NULL, last_error = %s, updated_at = %s "
                "WHERE id = %s AND status = 'running' AND attempts < %s",
                (now + timedelta(seconds=max(0, delay_seconds)), error, now,
                 identifier, self.max_attempts),
            )
            if result.rowcount == 1:
                return True
            connection.execute(
                "UPDATE worker_tasks SET status = 'failed', lease_until = NULL, "
                "last_error = COALESCE(%s, 'Maximum attempts reached.'), updated_at = %s "
                "WHERE id = %s AND status = 'running'",
                (error, now, identifier),
            )
            return False

    def extend(self, identifier: str, *, seconds: int = 60) -> bool:
        now = datetime.now(timezone.utc)
        with self._connect() as connection:
            result = connection.execute(
                "UPDATE worker_tasks SET lease_until = %s, updated_at = %s "
                "WHERE id = %s AND status = 'running'",
                (now + timedelta(seconds=max(1, seconds)), now, identifier),
            )
            return result.rowcount == 1
