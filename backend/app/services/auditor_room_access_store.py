"""Auditor-room public access rows with atomic view consumption."""

from __future__ import annotations

import hmac
import json
import sqlite3
from typing import Protocol

from app.core.workspace_store import transaction


class AuditorRoomAccessStore(Protocol):
    def publish(self, room_id, token_sha256, snapshot, expires_at, max_views) -> None: ...
    def revoke(self, room_id) -> None: ...
    def consume(self, room_id, token_sha256, now) -> dict | None: ...


class SQLiteAuditorRoomAccessStore:
    @staticmethod
    def _ensure(db) -> None:
        db.row_factory = sqlite3.Row
        db.execute(
            "CREATE TABLE IF NOT EXISTS auditor_room_access ("
            "room_id TEXT PRIMARY KEY, token_sha256 TEXT NOT NULL, snapshot TEXT NOT NULL, "
            "expires_at REAL NOT NULL, max_views INTEGER NOT NULL CHECK(max_views BETWEEN 1 AND 1000), "
            "views INTEGER NOT NULL DEFAULT 0, revoked INTEGER NOT NULL DEFAULT 0)"
        )

    def publish(self, room_id, token_sha256, snapshot, expires_at, max_views):
        with transaction() as db:
            self._ensure(db)
            db.execute(
                "INSERT INTO auditor_room_access "
                "(room_id,token_sha256,snapshot,expires_at,max_views) VALUES (?,?,?,?,?)",
                (room_id, token_sha256, json.dumps(snapshot, ensure_ascii=False),
                 expires_at, max_views),
            )

    def revoke(self, room_id):
        with transaction() as db:
            self._ensure(db)
            db.execute("UPDATE auditor_room_access SET revoked=1 WHERE room_id=?", (room_id,))

    def consume(self, room_id, token_sha256, now):
        with transaction() as db:
            self._ensure(db)
            row = db.execute(
                "SELECT token_sha256,snapshot,expires_at,max_views,views,revoked "
                "FROM auditor_room_access WHERE room_id=?", (room_id,),
            ).fetchone()
            if row is None:
                return None
            matched = hmac.compare_digest(token_sha256, row["token_sha256"])
            if not matched or row["revoked"] or row["expires_at"] <= now or row["views"] >= row["max_views"]:
                return None
            result = db.execute(
                "UPDATE auditor_room_access SET views=views+1 "
                "WHERE room_id=? AND revoked=0 AND expires_at>? AND views<max_views",
                (room_id, now),
            )
            if result.rowcount != 1:
                return None
            return json.loads(row["snapshot"])


class PostgresAuditorRoomAccessStore:
    def __init__(self, url: str):
        self.url = url

    def _connect(self):
        try:
            import psycopg
            from psycopg.rows import dict_row
        except ImportError as error:
            raise RuntimeError(
                "psycopg is required for the Postgres auditor-room store. "
                "Install backend/requirements-scaling.txt."
            ) from error
        return psycopg.connect(self.url, row_factory=dict_row)

    def publish(self, room_id, token_sha256, snapshot, expires_at, max_views):
        from psycopg.types.json import Jsonb

        with self._connect() as connection:
            connection.execute(
                "INSERT INTO auditor_room_access "
                "(room_id,token_sha256,snapshot,expires_at,max_views) VALUES (%s,%s,%s,%s,%s)",
                (room_id, token_sha256, Jsonb(snapshot), expires_at, max_views),
            )

    def revoke(self, room_id):
        with self._connect() as connection:
            connection.execute(
                "UPDATE auditor_room_access SET revoked=TRUE WHERE room_id=%s", (room_id,),
            )

    def consume(self, room_id, token_sha256, now):
        with self._connect() as connection:
            row = connection.execute(
                "SELECT token_sha256,snapshot,expires_at,max_views,views,revoked "
                "FROM auditor_room_access WHERE room_id=%s FOR UPDATE", (room_id,),
            ).fetchone()
            if row is None:
                return None
            matched = hmac.compare_digest(token_sha256, row["token_sha256"])
            if not matched or row["revoked"] or row["expires_at"] <= now or row["views"] >= row["max_views"]:
                return None
            result = connection.execute(
                "UPDATE auditor_room_access SET views=views+1 "
                "WHERE room_id=%s AND revoked=FALSE AND expires_at>%s AND views<max_views",
                (room_id, now),
            )
            if result.rowcount != 1:
                return None
            return row["snapshot"]
