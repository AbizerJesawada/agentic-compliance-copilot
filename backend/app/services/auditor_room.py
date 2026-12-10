"""Manually redacted, reviewer-frozen excerpts; never an automatic PII guarantee."""
from __future__ import annotations

import hashlib
import re
import secrets
from datetime import datetime, timezone

from fastapi import HTTPException

from app.services import assurance_store as store
from app.services.assurance_record_store import AssuranceConflictError, AssuranceNotFoundError
from app.services.auditor_room_access_store import SQLiteAuditorRoomAccessStore
from app.services.storage import (
    assurance_record_store,
    auditor_room_access_store,
    auditor_room_store,
)

KIND = "audit_room"
LABEL = "Manual redaction approved"


def prepare(db):
    """Compatibility helper for SQLite test/ops fixtures."""
    SQLiteAuditorRoomAccessStore._ensure(db)
    store.prepare(db)


def create_draft(items: list[dict], user: dict) -> dict:
    if user["role"] not in {"analyst", "reviewer", "admin"}:
        raise HTTPException(403, "Analyst access is required.")
    if not 1 <= len(items) <= 8 or sum(len(item["quote"]) for item in items) > 20000:
        raise HTTPException(422, "Select 1-8 excerpts totaling at most 20,000 characters.")
    selected = []
    for item in items:
        quote = item["quote"]
        store.document_snapshot(item["document_id"], quote, max_chars=20000)
        redactions = list(dict.fromkeys(item.get("redactions", [])))
        if sum(map(len, redactions)) > 20000:
            raise HTTPException(422, "Literal redaction selections exceed 20,000 characters.")
        if any(not value or value not in quote for value in redactions):
            raise HTTPException(422, "Each literal redaction must occur in the selected excerpt.")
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
    return assurance_record_store().create_record(
        KIND, user["username"], {"status": "draft", "items": selected}, "auditor_room.drafted",
    )


def get_room(room_id: str, user: dict) -> dict:
    try:
        return assurance_record_store().get_record(room_id, KIND, user)
    except AssuranceNotFoundError as error:
        raise HTTPException(404, "Auditor room not found.") from error


def list_rooms(user: dict) -> list[dict]:
    return assurance_record_store().list_records(KIND, user)


def reviewer(user: dict):
    if user["role"] not in {"reviewer", "admin"}:
        raise HTTPException(403, "Reviewer access is required.")


def publish(room_id: str, user: dict, *, expected_revision: int, note: str,
            expires_in_hours: int, max_views: int) -> dict:
    reviewer(user)
    if not note.strip() or not 1 <= expires_in_hours <= 168 or not 1 <= max_views <= 1000:
        raise HTTPException(422, "Enter a review note, expiry up to seven days, and view cap up to 1,000.")
    record = get_room(room_id, user)
    if record["owner"] == user["username"]:
        raise HTTPException(403, "A different reviewer must approve this draft.")
    if record["data"]["status"] != "draft":
        raise HTTPException(409, "Only an unpublished draft can be approved.")
    data = {**record["data"], "status": "published", "reviewer": user["username"],
            "reviewer_note": note.strip(), "reviewed_at": store.utcnow(),
            "expires_at": (datetime.now(timezone.utc)).isoformat(), "max_views": max_views}
    snapshot = {"label": LABEL, "items": [
        {"title": f"Evidence {index + 1}", "text": item["redacted_text"], "source_sha256": item["source_sha256"]}
        for index, item in enumerate(data["items"])]}
    token = secrets.token_urlsafe(32)
    try:
        updated = auditor_room_store().publish(
            room_id, user, expected_revision, note.strip(), expires_in_hours,
            max_views, hashlib.sha256(token.encode()).hexdigest(), snapshot,
        )
    except AssuranceNotFoundError as error:
        raise HTTPException(404, "Auditor room not found.") from error
    except AssuranceConflictError as error:
        raise HTTPException(409, "This room changed. Reload before deciding.") from error
    return {"record": updated, "token": token}


def revoke(room_id: str, user: dict, *, expected_revision: int, note: str) -> dict:
    reviewer(user)
    if not note.strip():
        raise HTTPException(422, "Enter a revocation note.")
    record = get_room(room_id, user)
    if record["data"]["status"] != "published":
        raise HTTPException(409, "Only a published room can be revoked.")
    try:
        return auditor_room_store().revoke(
            room_id, user, expected_revision, note.strip(),
        )
    except AssuranceNotFoundError as error:
        raise HTTPException(404, "Auditor room not found.") from error
    except AssuranceConflictError as error:
        raise HTTPException(409, "This room changed. Reload before deciding.") from error


def public_view(room_id: str, token: str | None) -> dict:
    from app.services.storage import auditor_room_access_store as _access_store

    supplied = hashlib.sha256((token or "").encode("utf-8")).hexdigest()
    snapshot = _access_store().consume(
        room_id, supplied, datetime.now(timezone.utc).timestamp(),
    )
    if snapshot is None:
        raise HTTPException(404, "Auditor room not found.")
    return snapshot
