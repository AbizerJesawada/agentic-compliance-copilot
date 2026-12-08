"""Shared transactional records and append-only snapshots for assurance features.

Operational records are owner-scoped; reviewers/admins can inspect workspace
records. Callers must enforce their own write/review role and separation of duty.
Events preserve when a fact was recorded independently of its claimed effective
period. No credentials, raw sharing tokens, or filesystem paths belong in data.
"""
from __future__ import annotations

import hashlib
import json
from datetime import datetime, timezone
from pathlib import Path
from uuid import uuid4

from fastapi import HTTPException
from app.services.audit_trail import append_audit
from app.services.document_registry import get_document


def utcnow() -> str:
    return datetime.now(timezone.utc).isoformat()


def prepare(db):
    db.execute("CREATE TABLE IF NOT EXISTS assurance_records ("
               "id TEXT PRIMARY KEY, kind TEXT NOT NULL, owner TEXT NOT NULL, "
               "created_at TEXT NOT NULL, updated_at TEXT NOT NULL, revision INTEGER NOT NULL, data TEXT NOT NULL)")
    db.execute("CREATE INDEX IF NOT EXISTS assurance_records_kind_owner "
               "ON assurance_records(kind,owner,created_at DESC,id)")
    db.execute("CREATE TABLE IF NOT EXISTS assurance_events ("
               "sequence INTEGER PRIMARY KEY AUTOINCREMENT, record_id TEXT NOT NULL, kind TEXT NOT NULL, "
               "owner TEXT NOT NULL, recorded_at TEXT NOT NULL, revision INTEGER NOT NULL, "
               "action TEXT NOT NULL, actor TEXT NOT NULL, data TEXT NOT NULL)")
    db.execute("CREATE INDEX IF NOT EXISTS assurance_events_time ON assurance_events(kind,recorded_at,sequence)")
    db.execute("CREATE INDEX IF NOT EXISTS assurance_events_record ON assurance_events(record_id,revision)")


def decode(row):
    if row is None:
        return None
    result = dict(zip(("id", "kind", "owner", "created_at", "updated_at", "revision", "data"), row))
    result["data"] = json.loads(result["data"])
    return result


def visible(record: dict, user: dict) -> bool:
    return record["owner"] == user["username"] or user["role"] in {"reviewer", "admin"}


def get_record(db, record_id: str, kind: str, user: dict) -> dict:
    prepare(db)
    row = db.execute("SELECT id,kind,owner,created_at,updated_at,revision,data FROM assurance_records "
                     "WHERE id=? AND kind=?", (record_id, kind)).fetchone()
    record = decode(row)
    if record is None or not visible(record, user):
        raise HTTPException(404, "Assurance record not found.")
    return record


def list_records(db, kind: str, user: dict, *, limit: int = 50, offset: int = 0) -> list[dict]:
    prepare(db)
    if user["role"] in {"reviewer", "admin"}:
        rows = db.execute("SELECT id,kind,owner,created_at,updated_at,revision,data FROM assurance_records "
                          "WHERE kind=? ORDER BY created_at DESC,id LIMIT ? OFFSET ?", (kind, min(limit, 100), max(offset, 0)))
    else:
        rows = db.execute("SELECT id,kind,owner,created_at,updated_at,revision,data FROM assurance_records "
                          "WHERE kind=? AND owner=? ORDER BY created_at DESC,id LIMIT ? OFFSET ?",
                          (kind, user["username"], min(limit, 100), max(offset, 0)))
    return [decode(row) for row in rows]


def _event(db, record: dict, actor: str, action: str):
    db.execute("INSERT INTO assurance_events (record_id,kind,owner,recorded_at,revision,action,actor,data) "
               "VALUES (?,?,?,?,?,?,?,?)", (record["id"], record["kind"], record["owner"], record["updated_at"],
                record["revision"], action, actor, json.dumps(record["data"], ensure_ascii=False)))
    append_audit(db, action, actor, {"record_id": record["id"], "kind": record["kind"], "revision": record["revision"]})


def create_record(db, kind: str, owner: str, data: dict, action: str, *, actor: str | None = None) -> dict:
    prepare(db)
    timestamp = utcnow()
    record = {"id": str(uuid4()), "kind": kind, "owner": owner, "created_at": timestamp,
              "updated_at": timestamp, "revision": 1, "data": data}
    db.execute("INSERT INTO assurance_records VALUES (?,?,?,?,?,?,?)",
               (record["id"], kind, owner, timestamp, timestamp, 1, json.dumps(data, ensure_ascii=False)))
    _event(db, record, actor or owner, action)
    return record


def revise_record(db, record_id: str, kind: str, user: dict, data: dict, action: str, *, expected_revision: int) -> dict:
    record = get_record(db, record_id, kind, user)
    updated = utcnow()
    result = db.execute("UPDATE assurance_records SET data=?, updated_at=?, revision=revision+1 "
                        "WHERE id=? AND kind=? AND revision=?",
                        (json.dumps(data, ensure_ascii=False), updated, record_id, kind, expected_revision))
    if result.rowcount != 1:
        raise HTTPException(409, "This record changed. Reload it before making a decision.")
    record.update(data=data, updated_at=updated, revision=record["revision"] + 1)
    _event(db, record, user["username"], action)
    return record


def document_snapshot(document_id: str, quote: str | None = None, *, max_chars: int = 20000) -> dict:
    """Read a bounded registered source, validate an exact quote, never expose paths."""
    record = get_document(document_id)
    if not record or record.get("status") == "deleting":
        raise HTTPException(404, "Source document not found.")
    try:
        with Path(record["extracted_text_path"]).open("rb") as source:
            payload = source.read(120001)
        if len(payload) > 120000:
            raise HTTPException(422, "The source exceeds the 120,000-byte assurance analysis limit.")
        text = payload.decode("utf-8")
    except (OSError, UnicodeError, KeyError) as error:
        raise HTTPException(422, "The selected source has no readable extracted text.") from error
    if not text.strip():
        raise HTTPException(422, "The selected source is empty.")
    if quote is not None:
        if not quote.strip() or quote not in text:
            raise HTTPException(422, "The source quote must match the extracted document exactly.")
        excerpt = quote
    else:
        excerpt = text[:max_chars]
    if len(excerpt) > max_chars:
        raise HTTPException(422, "Select a shorter source excerpt.")
    return {"document_id": document_id, "document_name": record["original_filename"],
            "document_version": record.get("version", 1), "sha256": hashlib.sha256(payload).hexdigest(),
            "text": excerpt, "truncated": quote is None and len(text) > max_chars}
