"""Manually redacted, reviewer-frozen excerpts; never an automatic PII guarantee."""
from __future__ import annotations

import hashlib
import hmac
import json
import re
import secrets
from datetime import datetime, timedelta, timezone

from fastapi import HTTPException
from app.core.workspace_store import transaction
from app.services import assurance_store as store

KIND = "audit_room"
LABEL = "Manual redaction approved"


def prepare(db):
    # Deliberately separate from generic records/events: no raw secret is persisted.
    db.execute("CREATE TABLE IF NOT EXISTS auditor_room_access ("
               "room_id TEXT PRIMARY KEY, token_sha256 TEXT NOT NULL, snapshot TEXT NOT NULL, "
               "expires_at REAL NOT NULL, max_views INTEGER NOT NULL CHECK(max_views BETWEEN 1 AND 1000), "
               "views INTEGER NOT NULL DEFAULT 0, revoked INTEGER NOT NULL DEFAULT 0)")


def create_draft(items: list[dict], user: dict) -> dict:
    if user["role"] not in {"analyst", "reviewer", "admin"}:
        raise HTTPException(403, "Analyst access is required.")
    if not 1 <= len(items) <= 8 or sum(len(item["quote"]) for item in items) > 20000:
        raise HTTPException(422, "Select 1–8 excerpts totaling at most 20,000 characters.")
    selected = []
    for item in items:
        quote = item["quote"]
        # Validates an explicit exact selected quote; never falls back to full text.
        store.document_snapshot(item["document_id"], quote, max_chars=20000)
        redactions = list(dict.fromkeys(item.get("redactions", [])))
        if sum(map(len, redactions)) > 20000:
            raise HTTPException(422, "Literal redaction selections exceed 20,000 characters.")
        if any(not value or value not in quote for value in redactions):
            raise HTTPException(422, "Each literal redaction must occur in the selected excerpt.")
        # Union exact match spans, including overlapping occurrences. Never regex,
        # and never reprocess replacement markers as user-supplied selections.
        masked = bytearray(len(quote))
        for value in redactions:
            start = quote.find(value)
            marker = b"\x01" * len(value)
            while start >= 0:
                masked[start:start + len(value)] = marker
                start = quote.find(value, start + 1)
        parts, cursor = [], 0
        while cursor < len(quote):
            if masked[cursor]:
                parts.append("[REDACTED]")
                while cursor < len(quote) and masked[cursor]:
                    cursor += 1
            else:
                parts.append(quote[cursor])
                cursor += 1
        redacted = "".join(parts)
        if len(redacted) > 20000:
            raise HTTPException(422, "The redacted excerpt exceeds 20,000 characters.")
        suggestions = []
        if item.get("suggest_emails"):
            suggestions = list(dict.fromkeys(re.findall(r"[A-Za-z0-9.!#$%&'*+/=?^_`{|}~-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}", quote)))[:100]
        selected.append({"document_id": item["document_id"], "original_text": quote,
                         "redacted_text": redacted, "source_sha256": hashlib.sha256(quote.encode("utf-8")).hexdigest(),
                         "redactions": redactions, "email_suggestions": suggestions})
    if sum(len(item["redacted_text"]) for item in selected) > 20000:
        raise HTTPException(422, "Redacted excerpts must total at most 20,000 characters.")
    with transaction() as db:
        return store.create_record(db, KIND, user["username"], {"status": "draft", "items": selected}, "auditor_room.drafted")


def get_room(room_id: str, user: dict) -> dict:
    with transaction() as db:
        return store.get_record(db, room_id, KIND, user)


def list_rooms(user: dict) -> list[dict]:
    with transaction() as db:
        return store.list_records(db, KIND, user)


def reviewer(user: dict):
    if user["role"] not in {"reviewer", "admin"}:
        raise HTTPException(403, "Reviewer access is required.")


def publish(room_id: str, user: dict, *, expected_revision: int, note: str,
            expires_in_hours: int, max_views: int) -> dict:
    reviewer(user)
    if not note.strip() or not 1 <= expires_in_hours <= 168 or not 1 <= max_views <= 1000:
        raise HTTPException(422, "Enter a review note, expiry up to seven days, and view cap up to 1,000.")
    with transaction() as db:
        prepare(db)
        record = store.get_record(db, room_id, KIND, user)
        if record["owner"] == user["username"]:
            raise HTTPException(403, "A different reviewer must approve this draft.")
        if record["data"]["status"] != "draft":
            raise HTTPException(409, "Only an unpublished draft can be approved.")
        expires = datetime.now(timezone.utc) + timedelta(hours=expires_in_hours)
        data = {**record["data"], "status": "published", "reviewer": user["username"],
                "reviewer_note": note.strip(), "reviewed_at": store.utcnow(),
                "expires_at": expires.isoformat(), "max_views": max_views}
        # Explicit whitelist. No source metadata, reviewer text or original is copied.
        snapshot = {"label": LABEL, "items": [
            {"title": f"Evidence {index + 1}", "text": item["redacted_text"], "source_sha256": item["source_sha256"]}
            for index, item in enumerate(data["items"])]}
        updated = store.revise_record(db, room_id, KIND, user, data, "auditor_room.published", expected_revision=expected_revision)
        token = secrets.token_urlsafe(32)
        db.execute("INSERT INTO auditor_room_access (room_id,token_sha256,snapshot,expires_at,max_views) VALUES (?,?,?,?,?)",
                   (room_id, hashlib.sha256(token.encode()).hexdigest(), json.dumps(snapshot, ensure_ascii=False), expires.timestamp(), max_views))
    return {"record": updated, "token": token}


def revoke(room_id: str, user: dict, *, expected_revision: int, note: str) -> dict:
    reviewer(user)
    if not note.strip():
        raise HTTPException(422, "Enter a revocation note.")
    with transaction() as db:
        prepare(db)
        record = store.get_record(db, room_id, KIND, user)
        if record["data"]["status"] != "published":
            raise HTTPException(409, "Only a published room can be revoked.")
        data = {**record["data"], "status": "revoked", "revoked_by": user["username"],
                "revoked_at": store.utcnow(), "revoke_note": note.strip()}
        updated = store.revise_record(db, room_id, KIND, user, data, "auditor_room.revoked", expected_revision=expected_revision)
        db.execute("UPDATE auditor_room_access SET revoked=1 WHERE room_id=?", (room_id,))
        return updated


def public_view(room_id: str, token: str | None) -> dict:
    with transaction() as db:
        prepare(db)
        row = db.execute("SELECT token_sha256,snapshot,expires_at,max_views,views,revoked FROM auditor_room_access WHERE room_id=?", (room_id,)).fetchone()
        supplied = hashlib.sha256((token or "").encode("utf-8")).hexdigest()
        matched = hmac.compare_digest(supplied, row[0] if row else "0" * 64)
        now = datetime.now(timezone.utc).timestamp()
        if not matched or not row or row[5] or row[2] <= now or row[4] >= row[3]:
            raise HTTPException(404, "Auditor room not found.")
        result = db.execute("UPDATE auditor_room_access SET views=views+1 WHERE room_id=? AND revoked=0 AND expires_at>? AND views<max_views", (room_id, now))
        if result.rowcount != 1:
            raise HTTPException(404, "Auditor room not found.")
        return json.loads(row[1])
