"""Owner-scoped, maker/checker exceptions; approved dates are immutable."""
from datetime import date, datetime, timedelta, timezone

from fastapi import HTTPException
from app.services import assurance_store as store


def today() -> date:
    return datetime.now(timezone.utc).date()


def require_text(value: str, label: str) -> str:
    if not value.strip():
        raise HTTPException(422, f"{label} must not be blank.")
    return value


def presentation(record: dict, *, on: date | None = None) -> dict:
    data = dict(record["data"])
    on = on or today()
    state = data["status"]
    if state == "approved":
        start, end = date.fromisoformat(data["valid_from"]), date.fromisoformat(data["expires_on"])
        if on > end:
            state = "expired"
        elif on < start:
            state = "scheduled"
        elif end <= on + timedelta(days=30):
            state = "expiring"
    return {**record, "data": {**data, "derived_state": state}}


def propose(records, user: dict, data: dict, *, source: dict) -> dict:
    for key in ("control_key", "reason", "compensating_control", "source_document_id", "source_quote"):
        require_text(data[key], key)
    start, end = date.fromisoformat(data["valid_from"]), date.fromisoformat(data["expires_on"])
    if end < start or (end - start).days + 1 > 365:
        raise HTTPException(422, "Exception lifetime must be between 1 and 365 UTC calendar days.")
    if end < today():
        raise HTTPException(422, "An expired exception cannot be proposed.")
    previous_id = data.get("renews_exception_id")
    if previous_id:
        previous = records.get_record(previous_id, "exception", user)
        if previous["owner"] != user["username"] or any(previous["data"][key] != data[key] for key in ("scope", "control_key")):
            raise HTTPException(422, "Renewals must reference your own exception with the exact same control and scope.")
        if previous["data"]["status"] not in {"approved", "revoked"}:
            raise HTTPException(422, "Only previously approved exceptions can be renewed.")
    record = records.create_record("exception", user["username"], {
        **data, "status": "pending_review", "source": source,
        "approved_at": None, "revoked_at": None,
    }, "exception.proposed")
    return presentation(record)


def decide(records, record_id: str, user: dict, decision: str, expected_revision: int, note: str) -> dict:
    if user["role"] not in {"reviewer", "admin"}:
        raise HTTPException(403, "Reviewer access is required.")
    require_text(note, "Reviewer note")
    record = records.get_record(record_id, "exception", user)
    if record["revision"] != expected_revision:
        raise HTTPException(409, "This record changed. Reload before deciding.")
    if record["owner"] == user["username"]:
        raise HTTPException(403, "A maker cannot approve, reject, or revoke their own exception, including an administrator.")
    data = dict(record["data"])
    expected_state = "approved" if decision == "revoke" else "pending_review"
    if data["status"] != expected_state:
        raise HTTPException(409, "This exception is not eligible for that decision.")
    if decision == "approve" and today() > date.fromisoformat(data["expires_on"]):
        raise HTTPException(409, "Expired proposals cannot be approved; submit a new proposal.")
    timestamp = store.utcnow()
    data.update(status={"approve": "approved", "reject": "rejected", "revoke": "revoked"}[decision],
                reviewer=user["username"], reviewer_note=note, reviewed_at=timestamp)
    if decision == "approve":
        data["approved_at"] = timestamp
        data["approval_note"] = note
    elif decision == "revoke":
        data["revoked_at"] = timestamp
        data["revocation_note"] = note
    return presentation(records.revise_record(record_id, "exception", user, data,
                                              "exception." + data["status"], expected_revision=expected_revision))
