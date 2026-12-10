"""Atomic auditor-room publish/revoke across assurance records and access rows."""

from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timezone
from typing import Protocol
from uuid import uuid4

from app.core.workspace_store import transaction
from app.services import assurance_store
from app.services.auditor_room_access_store import SQLiteAuditorRoomAccessStore
from app.services.assurance_record_store import AssuranceConflictError, AssuranceNotFoundError
from app.services.core_review_store import ReviewConflictError


class AuditorRoomStore(Protocol):
    def publish(self, room_id, user, expected_revision, note, expires_in_hours, max_views, token_sha256, snapshot) -> dict: ...
    def revoke(self, room_id, user, expected_revision, note) -> dict: ...


class SQLiteAuditorRoomStore:
    def publish(self, room_id, user, expected_revision, note, expires_in_hours, max_views, token_sha256, snapshot):
        from datetime import timedelta

        now = datetime.now(timezone.utc)
        expires = now + timedelta(hours=expires_in_hours)
        with transaction() as db:
            assurance_store.prepare(db)
            SQLiteAuditorRoomAccessStore._ensure(db)
            db.row_factory = sqlite3.Row
            row = db.execute(
                "SELECT * FROM assurance_records WHERE id=? AND kind='audit_room'", (room_id,),
            ).fetchone()
            if row is None:
                raise AssuranceNotFoundError("Auditor room not found.")
            record = assurance_store.decode(tuple(row))
            if record["owner"] == user["username"]:
                raise ReviewConflictError("A different reviewer must approve this draft.")
            if record["revision"] != expected_revision:
                raise AssuranceConflictError("Auditor room revision conflict.")
            if record["data"].get("status") != "draft":
                raise ReviewConflictError("Only an unpublished draft can be approved.")
            data = {**record["data"], "status": "published", "reviewer": user["username"],
                    "reviewer_note": note, "reviewed_at": assurance_store.utcnow(),
                    "expires_at": expires.isoformat(), "max_views": max_views}
            db.execute(
                "UPDATE assurance_records SET data=?,updated_at=?,revision=revision+1 "
                "WHERE id=? AND kind='audit_room' AND revision=?",
                (json.dumps(data, ensure_ascii=False), assurance_store.utcnow(),
                 room_id, expected_revision),
            )
            record.update(data=data, revision=record["revision"] + 1,
                          updated_at=assurance_store.utcnow())
            assurance_store._event(db, record, user["username"], "auditor_room.published")
            db.execute(
                "INSERT INTO auditor_room_access "
                "(room_id,token_sha256,snapshot,expires_at,max_views) VALUES (?,?,?,?,?)",
                (room_id, token_sha256, json.dumps(snapshot, ensure_ascii=False),
                 expires.timestamp(), max_views),
            )
            return record

    def revoke(self, room_id, user, expected_revision, note):
        with transaction() as db:
            assurance_store.prepare(db)
            SQLiteAuditorRoomAccessStore._ensure(db)
            db.row_factory = sqlite3.Row
            row = db.execute(
                "SELECT * FROM assurance_records WHERE id=? AND kind='audit_room'", (room_id,),
            ).fetchone()
            if row is None:
                raise AssuranceNotFoundError("Auditor room not found.")
            record = assurance_store.decode(tuple(row))
            if record["revision"] != expected_revision:
                raise AssuranceConflictError("Auditor room revision conflict.")
            if record["data"].get("status") != "published":
                raise ReviewConflictError("Only a published room can be revoked.")
            data = {**record["data"], "status": "revoked", "revoked_by": user["username"],
                    "revoked_at": assurance_store.utcnow(), "revoke_note": note}
            db.execute(
                "UPDATE assurance_records SET data=?,updated_at=?,revision=revision+1 "
                "WHERE id=? AND kind='audit_room' AND revision=?",
                (json.dumps(data, ensure_ascii=False), assurance_store.utcnow(),
                 room_id, expected_revision),
            )
            record.update(data=data, revision=record["revision"] + 1,
                          updated_at=assurance_store.utcnow())
            assurance_store._event(db, record, user["username"], "auditor_room.revoked")
            db.execute("UPDATE auditor_room_access SET revoked=1 WHERE room_id=?", (room_id,))
            return record


class PostgresAuditorRoomStore:
    def __init__(self, url: str):
        self.url = url

    def _connect(self):
        try:
            import psycopg
            from psycopg.rows import dict_row
        except ImportError as error:
            raise RuntimeError("psycopg is required for the Postgres auditor-room store.") from error
        return psycopg.connect(self.url, row_factory=dict_row)

    def publish(self, room_id, user, expected_revision, note, expires_in_hours, max_views, token_sha256, snapshot):
        from datetime import timedelta
        from psycopg.types.json import Jsonb

        now = datetime.now(timezone.utc)
        expires = now + timedelta(hours=expires_in_hours)
        with self._connect() as connection:
            row = connection.execute(
                "SELECT * FROM assurance_records WHERE id=%s AND kind='audit_room' FOR UPDATE",
                (room_id,),
            ).fetchone()
            if row is None:
                raise AssuranceNotFoundError("Auditor room not found.")
            if row["owner"] == user["username"]:
                raise ReviewConflictError("A different reviewer must approve this draft.")
            if int(row["revision"]) != expected_revision:
                raise AssuranceConflictError("Auditor room revision conflict.")
            if row["data"].get("status") != "draft":
                raise ReviewConflictError("Only an unpublished draft can be approved.")
            data = {**row["data"], "status": "published", "reviewer": user["username"],
                    "reviewer_note": note, "reviewed_at": assurance_store.utcnow(),
                    "expires_at": expires.isoformat(), "max_views": max_views}
            connection.execute(
                "UPDATE assurance_records SET data=%s,updated_at=%s,revision=revision+1 "
                "WHERE id=%s AND kind='audit_room' AND revision=%s",
                (Jsonb(data), now, room_id, expected_revision),
            )
            record = dict(row)
            record.update(data=data, revision=int(row["revision"]) + 1, updated_at=now)
            connection.execute(
                "INSERT INTO assurance_events "
                "(record_id,kind,owner,recorded_at,revision,action,actor,data) "
                "VALUES (%s,'audit_room',%s,%s,%s,'auditor_room.published',%s,%s)",
                (room_id, row["owner"], now, record["revision"], user["username"], Jsonb(data)),
            )
            connection.execute(
                "INSERT INTO audit_events (id,\"timestamp\",action,username,details) "
                "VALUES (%s,%s,'auditor_room.published',%s,%s)",
                (str(uuid4()), now, user["username"], Jsonb({"record_id": room_id})),
            )
            connection.execute(
                "INSERT INTO auditor_room_access "
                "(room_id,token_sha256,snapshot,expires_at,max_views) VALUES (%s,%s,%s,%s,%s)",
                (room_id, token_sha256, Jsonb(snapshot), expires.timestamp(), max_views),
            )
            return record

    def revoke(self, room_id, user, expected_revision, note):
        from psycopg.types.json import Jsonb

        now = datetime.now(timezone.utc)
        with self._connect() as connection:
            row = connection.execute(
                "SELECT * FROM assurance_records WHERE id=%s AND kind='audit_room' FOR UPDATE",
                (room_id,),
            ).fetchone()
            if row is None:
                raise AssuranceNotFoundError("Auditor room not found.")
            if int(row["revision"]) != expected_revision:
                raise AssuranceConflictError("Auditor room revision conflict.")
            if row["data"].get("status") != "published":
                raise ReviewConflictError("Only a published room can be revoked.")
            data = {**row["data"], "status": "revoked", "revoked_by": user["username"],
                    "revoked_at": assurance_store.utcnow(), "revoke_note": note}
            connection.execute(
                "UPDATE assurance_records SET data=%s,updated_at=%s,revision=revision+1 "
                "WHERE id=%s AND kind='audit_room' AND revision=%s",
                (Jsonb(data), now, room_id, expected_revision),
            )
            record = dict(row)
            record.update(data=data, revision=int(row["revision"]) + 1, updated_at=now)
            connection.execute(
                "INSERT INTO assurance_events "
                "(record_id,kind,owner,recorded_at,revision,action,actor,data) "
                "VALUES (%s,'audit_room',%s,%s,%s,'auditor_room.revoked',%s,%s)",
                (room_id, row["owner"], now, record["revision"], user["username"], Jsonb(data)),
            )
            connection.execute(
                "INSERT INTO audit_events (id,\"timestamp\",action,username,details) "
                "VALUES (%s,%s,'auditor_room.revoked',%s,%s)",
                (str(uuid4()), now, user["username"], Jsonb({"record_id": room_id})),
            )
            connection.execute(
                "UPDATE auditor_room_access SET revoked=TRUE WHERE room_id=%s", (room_id,),
            )
            return record
