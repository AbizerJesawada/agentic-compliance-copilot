"""Revoke restored sessions/grants before any application writer is restarted.

No app/config imports. A restoration must not resurrect a sharing grant that was
revoked after the backup or accept stolen pre-incident sessions.
"""
from __future__ import annotations

import json
import sqlite3
from app.ops.paths import workspace_root
from datetime import datetime, timezone
from pathlib import Path
from uuid import uuid4

PENDING = ".restore-access-pending"


def reset_restored_access(data_dir: Path, *, offline_confirmed: bool) -> dict:
    if offline_confirmed is not True:
        raise ValueError("Stop all application writers and explicitly confirm offline operation")
    root, database = workspace_root(data_dir)
    db = sqlite3.connect(database.as_uri() + "?mode=rw", uri=True, timeout=5)
    try:
        db.execute("PRAGMA trusted_schema=OFF")
        db.execute("BEGIN IMMEDIATE")
        tables = {row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        required = {
            "auth_sessions": "session_hash username role expires_at",
            "audit_events": "sequence id timestamp action username details",
        }
        if "auditor_room_access" in tables:
            required.update({
                "auditor_room_access": "room_id token_sha256 snapshot expires_at max_views views revoked",
                "assurance_records": "id kind owner created_at updated_at revision data",
                "assurance_events": "sequence record_id kind owner recorded_at revision action actor data",
            })
        for name, columns in required.items():
            if name not in tables or [row[1] for row in db.execute("PRAGMA table_info(" + name + ")")] != columns.split():
                raise ValueError("Unsupported restored access schema")
            if db.execute("SELECT 1 FROM sqlite_master WHERE type='trigger' AND tbl_name=?", (name,)).fetchone():
                raise ValueError("Restored access triggers are not supported")
        timestamp = datetime.now(timezone.utc).isoformat()
        rooms = []
        if "auditor_room_access" in tables:
            for record_id, owner, revision, payload in db.execute(
                "SELECT id,owner,revision,data FROM assurance_records WHERE kind='audit_room'"
            ):
                data = json.loads(payload)
                if not isinstance(data, dict):
                    raise ValueError("Invalid room data in restored workspace")
                if data.get("status") == "published":
                    data.update(status="revoked", revoked_by="system:restore", revoked_at=timestamp,
                                revoke_note="Access invalidated after offline restore; publish a newly reviewed package.")
                    rooms.append((record_id, owner, revision + 1, json.dumps(data, ensure_ascii=False)))
        sessions = db.execute("SELECT COUNT(*) FROM auth_sessions").fetchone()[0]
        db.execute("DELETE FROM auth_sessions")
        grants = 0
        if "auditor_room_access" in tables:
            grants = db.execute("SELECT COUNT(*) FROM auditor_room_access WHERE revoked=0").fetchone()[0]
            db.execute("UPDATE auditor_room_access SET revoked=1")
            for record_id, owner, revision, payload in rooms:
                db.execute("UPDATE assurance_records SET data=?,revision=?,updated_at=? WHERE id=?", (payload, revision, timestamp, record_id))
                db.execute("INSERT INTO assurance_events (record_id,kind,owner,recorded_at,revision,action,actor,data) "
                           "VALUES (?,'audit_room',?,?,?,'auditor_room.restore_revoked','system:restore',?)",
                           (record_id, owner, timestamp, revision, payload))
        event_id = str(uuid4())
        counts = {"sessions_revoked": sessions, "public_grants_revoked": grants, "rooms_revised": len(rooms)}
        db.execute("INSERT INTO audit_events (id,timestamp,action,username,details) VALUES (?,?,?,'system:restore',?)",
                   (event_id, timestamp, "workspace.restore_access_reset", json.dumps(counts)))
        db.commit()
        return {"status": "access_reset_complete", **counts, "audit_event_id": event_id}
    except BaseException:
        db.rollback()
        raise
    finally:
        db.close()
