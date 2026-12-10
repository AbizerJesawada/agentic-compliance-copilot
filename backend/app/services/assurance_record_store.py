"""Assurance record/event contract for the multi-replica branch.

SQLite delegates to the shipped assurance store. Postgres mirrors owner/reviewer
visibility, optimistic revision checks, append-only events and audit entries
against the core schema. The adapter is not wired yet.
"""

from __future__ import annotations

import json
from datetime import datetime, timezone
from typing import Protocol
from uuid import uuid4

from fastapi import HTTPException

from app.core.workspace_store import transaction
from app.services import assurance_store


class AssuranceNotFoundError(ValueError):
    pass


class AssuranceConflictError(ValueError):
    pass


def _visible(record: dict, user: dict) -> bool:
    return record["owner"] == user["username"] or user["role"] in {"reviewer", "admin"}


class AssuranceRecordStore(Protocol):
    def create_record(self, kind, owner, data, action, *, actor=None) -> dict: ...
    def get_record(self, record_id, kind, user) -> dict: ...
    def list_records(self, kind, user, *, limit=50, offset=0) -> list[dict]: ...
    def revise_record(self, record_id, kind, user, data, action, *, expected_revision) -> dict: ...
    def historical_records(self, user, known_at) -> list[dict]: ...


class SQLiteAssuranceRecordStore:
    def create_record(self, kind, owner, data, action, *, actor=None):
        with transaction() as db:
            return assurance_store.create_record(db, kind, owner, data, action, actor=actor)

    def get_record(self, record_id, kind, user):
        with transaction() as db:
            try:
                return assurance_store.get_record(db, record_id, kind, user)
            except HTTPException as error:
                if error.status_code == 404:
                    raise AssuranceNotFoundError("Assurance record not found.") from error
                raise

    def list_records(self, kind, user, *, limit=50, offset=0):
        with transaction() as db:
            return assurance_store.list_records(db, kind, user, limit=limit, offset=offset)

    def revise_record(self, record_id, kind, user, data, action, *, expected_revision):
        with transaction() as db:
            try:
                return assurance_store.revise_record(
                    db, record_id, kind, user, data, action, expected_revision=expected_revision,
                )
            except HTTPException as error:
                if error.status_code == 404:
                    raise AssuranceNotFoundError("Assurance record not found.") from error
                if error.status_code == 409:
                    raise AssuranceConflictError("Assurance record revision conflict.") from error
                raise

    def historical_records(self, user, known_at):
        with transaction() as db:
            assurance_store.prepare(db)
            sql = (
                "SELECT sequence,record_id,kind,owner,recorded_at,revision,action,actor,data "
                "FROM assurance_events WHERE kind IN ('exception','policy_timeline','live_run','vendor_evaluation') "
                "AND recorded_at<=?"
            )
            args = [known_at.isoformat()]
            if user["role"] not in {"reviewer", "admin"}:
                sql += " AND owner=?"
                args.append(user["username"])
            rows = db.execute(sql, tuple(args)).fetchall()
        return [
            {
                "sequence": row[0], "id": row[1], "kind": row[2], "owner": row[3],
                "recorded_at": row[4], "revision": row[5], "action": row[6],
                "actor": row[7], "data": json.loads(row[8]),
            }
            for row in rows
        ]


class PostgresAssuranceRecordStore:
    def __init__(self, url: str):
        self.url = url

    def _connect(self):
        try:
            import psycopg
            from psycopg.rows import dict_row
        except ImportError as error:
            raise RuntimeError(
                "psycopg is required for the Postgres assurance store. "
                "Install backend/requirements-scaling.txt."
            ) from error
        return psycopg.connect(self.url, row_factory=dict_row)

    @staticmethod
    def _decode(row: dict | None) -> dict | None:
        return None if row is None else dict(row)

    def _event(self, connection, record: dict, actor: str, action: str) -> None:
        from psycopg.types.json import Jsonb

        connection.execute(
            "INSERT INTO assurance_events "
            "(record_id, kind, owner, recorded_at, revision, action, actor, data) "
            "VALUES (%s, %s, %s, %s, %s, %s, %s, %s)",
            (record["id"], record["kind"], record["owner"], record["updated_at"],
             record["revision"], action, actor, Jsonb(record["data"])),
        )
        connection.execute(
            "INSERT INTO audit_events (id, \"timestamp\", action, username, details) "
            "VALUES (%s, %s, %s, %s, %s)",
            (str(uuid4()), datetime.now(timezone.utc), action, actor,
             Jsonb({"record_id": record["id"], "kind": record["kind"],
                    "revision": record["revision"]})),
        )

    def create_record(self, kind, owner, data, action, *, actor=None):
        from psycopg.types.json import Jsonb

        timestamp = datetime.now(timezone.utc)
        record = {
            "id": str(uuid4()), "kind": kind, "owner": owner,
            "created_at": timestamp, "updated_at": timestamp,
            "revision": 1, "data": data,
        }
        with self._connect() as connection:
            connection.execute(
                "INSERT INTO assurance_records "
                "(id, kind, owner, created_at, updated_at, revision, data) "
                "VALUES (%s, %s, %s, %s, %s, %s, %s)",
                (record["id"], kind, owner, timestamp, timestamp, 1, Jsonb(data)),
            )
            self._event(connection, record, actor or owner, action)
        return record

    def get_record(self, record_id, kind, user):
        with self._connect() as connection:
            row = connection.execute(
                "SELECT * FROM assurance_records WHERE id = %s AND kind = %s",
                (record_id, kind),
            ).fetchone()
        record = self._decode(row)
        if record is None or not _visible(record, user):
            raise AssuranceNotFoundError("Assurance record not found.")
        return record

    def list_records(self, kind, user, *, limit=50, offset=0):
        with self._connect() as connection:
            if user["role"] in {"reviewer", "admin"}:
                rows = connection.execute(
                    "SELECT * FROM assurance_records WHERE kind = %s "
                    "ORDER BY created_at DESC, id LIMIT %s OFFSET %s",
                    (kind, min(limit, 100), max(offset, 0)),
                ).fetchall()
            else:
                rows = connection.execute(
                    "SELECT * FROM assurance_records WHERE kind = %s AND owner = %s "
                    "ORDER BY created_at DESC, id LIMIT %s OFFSET %s",
                    (kind, user["username"], min(limit, 100), max(offset, 0)),
                ).fetchall()
        return [dict(row) for row in rows]

    def revise_record(self, record_id, kind, user, data, action, *, expected_revision):
        from psycopg.types.json import Jsonb

        with self._connect() as connection:
            row = connection.execute(
                "SELECT * FROM assurance_records WHERE id = %s AND kind = %s FOR UPDATE",
                (record_id, kind),
            ).fetchone()
            record = self._decode(row)
            if record is None or not _visible(record, user):
                raise AssuranceNotFoundError("Assurance record not found.")
            if int(record["revision"]) != int(expected_revision):
                raise AssuranceConflictError("Assurance record revision conflict.")
            updated = datetime.now(timezone.utc)
            result = connection.execute(
                "UPDATE assurance_records SET data = %s, updated_at = %s, revision = revision + 1 "
                "WHERE id = %s AND kind = %s AND revision = %s",
                (Jsonb(data), updated, record_id, kind, expected_revision),
            )
            if result.rowcount != 1:
                raise AssuranceConflictError("Assurance record revision conflict.")
            record.update(data=data, updated_at=updated, revision=int(record["revision"]) + 1)
            self._event(connection, record, user["username"], action)
            return record

    def historical_records(self, user, known_at):
        with self._connect() as connection:
            sql = (
                "SELECT sequence,record_id,kind,owner,recorded_at,revision,action,actor,data "
                "FROM assurance_events WHERE kind IN "
                "('exception','policy_timeline','live_run','vendor_evaluation') "
                "AND recorded_at <= %s"
            )
            args = [known_at]
            if user["role"] not in {"reviewer", "admin"}:
                sql += " AND owner = %s"
                args.append(user["username"])
            rows = connection.execute(sql, tuple(args)).fetchall()
        return [
            {
                "sequence": row["sequence"], "id": row["record_id"], "kind": row["kind"],
                "owner": row["owner"],
                "recorded_at": row["recorded_at"].astimezone(timezone.utc).isoformat(),
                "revision": row["revision"], "action": row["action"],
                "actor": row["actor"], "data": row["data"],
            }
            for row in rows
        ]
