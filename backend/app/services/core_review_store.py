"""Application-level review contracts for controls and obligation reports.

These adapters are intentionally not wired into the API yet. The SQLite adapter
preserves current behaviour; the Postgres adapter proves decision+audit
atomicity against ``deploy/scaling/postgres/core.sql``. Wiring waits until the
rest of the relational core is ported.
"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Protocol
from uuid import uuid4

from app.core.workspace_store import transaction
from app.services.audit_trail import append_audit


CONTROL_DECISIONS = {"approved", "rejected"}
OBLIGATION_DECISIONS = {"accepted", "changes_requested"}


class ReviewNotFoundError(ValueError):
    pass


class ReviewConflictError(ValueError):
    pass


class ReviewStore(Protocol):
    def review_control(self, control_id: str, decision: str, reviewer: str, note: str | None = None) -> dict: ...
    def review_obligation(self, report_id: str, decision: str, reviewer: str, note: str) -> dict: ...


class SQLiteReviewStore:
    def review_control(self, control_id: str, decision: str, reviewer: str, note: str | None = None) -> dict:
        from app.services import control_review

        if decision not in CONTROL_DECISIONS:
            raise ValueError("Decision must be either 'approved' or 'rejected'.")
        with transaction() as db:
            control_review._ensure(db)
            row = db.execute(
                f"SELECT {', '.join(control_review.COLUMNS)} FROM control_reviews WHERE id = ?",
                (control_id,),
            ).fetchone()
            if row is None:
                raise ReviewNotFoundError("Control review record not found.")
            control = control_review._row_to_dict(row)
            if control.get("status") != "pending_review":
                raise ReviewConflictError("This control already has a reviewer decision.")
            reviewed_at = datetime.now(timezone.utc).isoformat()
            db.execute(
                "UPDATE control_reviews SET status = ?, reviewer = ?, review_note = ?, "
                "reviewed_at = ? WHERE id = ?",
                (decision, reviewer, note, reviewed_at, control_id),
            )
            append_audit(db, f"control.{decision}", reviewer, {
                "control_id": control_id,
                "control_name": control.get("control_name"),
            })
            control.update({
                "status": decision, "reviewer": reviewer,
                "review_note": note, "reviewed_at": reviewed_at,
            })
            return control

    def review_obligation(self, report_id: str, decision: str, reviewer: str, note: str) -> dict:
        if decision not in OBLIGATION_DECISIONS:
            raise ValueError("Decision must be 'accepted' or 'changes_requested'.")
        columns = (
            "id", "owner", "created_at", "status", "document_count",
            "obligation_count", "conflict_count", "high_priority_test_count",
            "data", "reviewer", "reviewed_at", "note",
        )
        with transaction() as db:
            row = db.execute(
                "SELECT * FROM obligation_reports WHERE id = ?", (report_id,),
            ).fetchone()
            if row is None:
                raise ReviewNotFoundError("Obligation report not found.")
            record = dict(zip(columns, row))
            if record["status"] != "pending_review":
                raise ReviewConflictError("This obligation report already has a reviewer decision.")
            reviewed_at = datetime.now(timezone.utc).isoformat()
            db.execute(
                "UPDATE obligation_reports SET status = ?, reviewer = ?, reviewed_at = ?, note = ? "
                "WHERE id = ? AND status = 'pending_review'",
                (decision, reviewer, reviewed_at, note, report_id),
            )
            append_audit(db, "obligations.reviewed", reviewer, {
                "report_id": report_id, "decision": decision,
            })
            record.update({
                "status": decision, "reviewer": reviewer,
                "reviewed_at": reviewed_at, "note": note,
            })
            return record


class PostgresReviewStore:
    def __init__(self, url: str):
        self.url = url

    def _connect(self):
        try:
            import psycopg
            from psycopg.rows import dict_row
        except ImportError as error:
            raise RuntimeError(
                "psycopg is required for the Postgres review store. "
                "Install backend/requirements-scaling.txt."
            ) from error
        return psycopg.connect(self.url, row_factory=dict_row)

    def _audit(self, connection, action: str, reviewer: str, details: dict) -> None:
        from psycopg.types.json import Jsonb

        connection.execute(
            "INSERT INTO audit_events (id, \"timestamp\", action, username, details) "
            "VALUES (%s, %s, %s, %s, %s)",
            (str(uuid4()), datetime.now(timezone.utc), action, reviewer, Jsonb(details)),
        )

    def load_controls(self) -> list[dict]:
        with self._connect() as connection:
            return [dict(row) for row in connection.execute(
                "SELECT * FROM control_reviews ORDER BY created_at, id"
            ).fetchall()]

    def save_pending_controls(self, discovered_controls: list[dict], query: str) -> list[dict]:
        from psycopg.types.json import Jsonb

        added = []
        with self._connect() as connection:
            existing = {
                (row["control_name"], row["evidence"])
                for row in connection.execute(
                    "SELECT control_name, evidence FROM control_reviews"
                ).fetchall()
            }
            for control in discovered_controls:
                key = (control.get("control_name"), control.get("evidence"))
                if key in existing:
                    continue
                record = {
                    "id": str(uuid4()),
                    "control_name": control.get("control_name") or "",
                    "evidence": control.get("evidence") or "",
                    "recommendation": control.get("recommendation"),
                    "status": "pending_review",
                    "discovered_from_query": query,
                    "created_at": datetime.now(timezone.utc),
                    "reviewed_at": None,
                    "reviewer": None,
                    "review_note": None,
                    "source": control.get("source"),
                }
                connection.execute(
                    "INSERT INTO control_reviews "
                    "(id, control_name, evidence, recommendation, status, discovered_from_query, "
                    "created_at, reviewed_at, reviewer, review_note, source) "
                    "VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)",
                    (record["id"], record["control_name"], record["evidence"],
                     record["recommendation"], record["status"], record["discovered_from_query"],
                     record["created_at"], record["reviewed_at"], record["reviewer"],
                     record["review_note"],
                     Jsonb(record["source"]) if record["source"] is not None else None),
                )
                existing.add(key)
                added.append(record)
        return added

    def review_control(self, control_id: str, decision: str, reviewer: str, note: str | None = None) -> dict:
        if decision not in CONTROL_DECISIONS:
            raise ValueError("Decision must be either 'approved' or 'rejected'.")
        reviewed_at = datetime.now(timezone.utc)
        with self._connect() as connection:
            row = connection.execute(
                "SELECT * FROM control_reviews WHERE id = %s FOR UPDATE", (control_id,),
            ).fetchone()
            if row is None:
                raise ReviewNotFoundError("Control review record not found.")
            if row["status"] != "pending_review":
                raise ReviewConflictError("This control already has a reviewer decision.")
            connection.execute(
                "UPDATE control_reviews SET status = %s, reviewer = %s, review_note = %s, "
                "reviewed_at = %s WHERE id = %s",
                (decision, reviewer, note, reviewed_at, control_id),
            )
            self._audit(connection, f"control.{decision}", reviewer, {
                "control_id": control_id, "control_name": row["control_name"],
            })
            row.update({
                "status": decision, "reviewer": reviewer,
                "review_note": note, "reviewed_at": reviewed_at,
            })
            return row

    def review_obligation(self, report_id: str, decision: str, reviewer: str, note: str) -> dict:
        if decision not in OBLIGATION_DECISIONS:
            raise ValueError("Decision must be 'accepted' or 'changes_requested'.")
        reviewed_at = datetime.now(timezone.utc)
        with self._connect() as connection:
            row = connection.execute(
                "SELECT * FROM obligation_reports WHERE id = %s FOR UPDATE", (report_id,),
            ).fetchone()
            if row is None:
                raise ReviewNotFoundError("Obligation report not found.")
            if row["status"] != "pending_review":
                raise ReviewConflictError("This obligation report already has a reviewer decision.")
            connection.execute(
                "UPDATE obligation_reports SET status = %s, reviewer = %s, reviewed_at = %s, "
                "note = %s WHERE id = %s",
                (decision, reviewer, reviewed_at, note, report_id),
            )
            self._audit(connection, "obligations.reviewed", reviewer, {
                "report_id": report_id, "decision": decision,
            })
            row.update({
                "status": decision, "reviewer": reviewer,
                "reviewed_at": reviewed_at, "note": note,
            })
            return row
