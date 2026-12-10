"""Control review queue backed by a normalized table."""

from __future__ import annotations

import json
from datetime import datetime, timezone
from uuid import uuid4

from app.core.config import settings
from app.core.migrations import ensure_schema_objects, legacy_imported, mark_legacy_imported
from app.core.workspace_store import load_state, transaction
from app.services.audit_trail import append_audit

REVIEW_QUEUE_DIR = settings.data_dir / "review_queue"
REVIEW_QUEUE_FILE = REVIEW_QUEUE_DIR / "controls.json"
VALID_DECISIONS = {"approved", "rejected"}


def _postgres_review():
    if settings.storage_backend != "postgres":
        return None
    from app.services.core_review_store import PostgresReviewStore

    return PostgresReviewStore(settings.postgres_url)

COLUMNS = (
    "id", "control_name", "evidence", "recommendation", "status",
    "discovered_from_query", "created_at", "reviewed_at", "reviewer",
    "review_note", "source",
)


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _row_to_dict(row) -> dict:
    control = dict(zip(COLUMNS, row))
    if isinstance(control.get("source"), str):
        try:
            control["source"] = json.loads(control["source"])
        except ValueError:
            control["source"] = None
    return control


def _ensure(db) -> None:
    ensure_schema_objects(db, 4, 7)
    if legacy_imported(db, "controls"):
        return
    for entry in load_state(db, "controls", REVIEW_QUEUE_FILE):
        if not entry.get("id"):
            continue
        source = entry.get("source")
        db.execute(
            f"INSERT OR IGNORE INTO control_reviews ({', '.join(COLUMNS)}) "
            f"VALUES ({', '.join('?' * len(COLUMNS))})",
            (
                entry["id"], entry.get("control_name") or "", entry.get("evidence") or "",
                entry.get("recommendation"), entry.get("status") or "pending_review",
                entry.get("discovered_from_query"), entry.get("created_at") or _now(),
                entry.get("reviewed_at"), entry.get("reviewer"), entry.get("review_note"),
                json.dumps(source, ensure_ascii=False) if source is not None else None,
            ),
        )
    mark_legacy_imported(db, "controls")


def load_controls() -> list[dict]:
    postgres = _postgres_review()
    if postgres is not None:
        return postgres.load_controls()
    with transaction() as db:
        _ensure(db)
        rows = db.execute(
            f"SELECT {', '.join(COLUMNS)} FROM control_reviews ORDER BY created_at, id"
        ).fetchall()
        return [_row_to_dict(row) for row in rows]


def save_pending_controls(discovered_controls: list[dict], query: str) -> list[dict]:
    postgres = _postgres_review()
    if postgres is not None:
        return postgres.save_pending_controls(discovered_controls, query)
    with transaction() as db:
        return _save_pending_controls(db, discovered_controls, query)


def _save_pending_controls(db, discovered_controls: list[dict], query: str) -> list[dict]:
    _ensure(db)
    existing = {
        (row[0], row[1])
        for row in db.execute(
            "SELECT control_name, evidence FROM control_reviews"
        ).fetchall()
    }
    added: list[dict] = []
    for control in discovered_controls:
        key = (control.get("control_name"), control.get("evidence"))
        if key in existing:
            continue
        record = {
            "id": str(uuid4()),
            "control_name": control["control_name"],
            "evidence": control["evidence"],
            "recommendation": control["recommendation"],
            "status": "pending_review",
            "discovered_from_query": query,
            "created_at": _now(),
            "reviewed_at": None,
            "reviewer": None,
            "review_note": None,
            "source": control.get("source"),
        }
        db.execute(
            f"INSERT INTO control_reviews ({', '.join(COLUMNS)}) "
            f"VALUES ({', '.join('?' * len(COLUMNS))})",
            (
                record["id"], record["control_name"], record["evidence"],
                record["recommendation"], record["status"], record["discovered_from_query"],
                record["created_at"], None, None, None,
                json.dumps(record["source"], ensure_ascii=False) if record["source"] else None,
            ),
        )
        existing.add(key)
        added.append(record)
    return added


def list_controls(status: str | None = None, search: str | None = None) -> list[dict]:
    controls = load_controls()
    if status is not None:
        controls = [control for control in controls if control.get("status") == status]
    if search:
        needle = search.lower().strip()
        controls = [
            control
            for control in controls
            if needle in (control.get("control_name") or "").lower()
            or needle in (control.get("evidence") or "").lower()
            or needle in (control.get("recommendation") or "").lower()
        ]
    return controls


def review_control(
    control_id: str,
    decision: str,
    reviewer: str,
    review_note: str | None = None,
) -> dict:
    if decision not in VALID_DECISIONS:
        raise ValueError("Decision must be either 'approved' or 'rejected'.")

    postgres = _postgres_review()
    if postgres is not None:
        return postgres.review_control(control_id, decision, reviewer, review_note)

    with transaction() as db:
        _ensure(db)
        row = db.execute(
            f"SELECT {', '.join(COLUMNS)} FROM control_reviews WHERE id = ?", (control_id,),
        ).fetchone()
        if row is None:
            raise ValueError("Control review record not found.")
        control = _row_to_dict(row)
        if control.get("status") != "pending_review":
            raise ValueError("Only controls with pending_review status can be reviewed.")

        reviewed_at = _now()
        db.execute(
            "UPDATE control_reviews SET status = ?, reviewer = ?, review_note = ?, "
            "reviewed_at = ? WHERE id = ?",
            (decision, reviewer, review_note, reviewed_at, control_id),
        )
        append_audit(db, f"control.{decision}", reviewer, {
            "control_id": control_id,
            "control_name": control.get("control_name"),
        })
        control.update({
            "status": decision, "reviewer": reviewer,
            "review_note": review_note, "reviewed_at": reviewed_at,
        })
        return control
