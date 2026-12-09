"""Impact-report persistence for the multi-replica cutover.

SQLite preserves the shipped API SQL. Postgres stores the same report and audit
in one transaction. The application switch selects this domain through
``app.services.storage``.
"""

from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timezone
from typing import Protocol
from uuid import uuid4

from app.core.workspace_store import transaction
from app.services.audit_trail import append_audit
from app.services.core_review_store import ReviewConflictError, ReviewNotFoundError

DECISIONS = {"reviewed", "changes_requested"}
SUMMARY_COLUMNS = (
    "id", "owner", "created_at", "status", "reviewer", "reviewed_at", "note",
)


class ImpactReportStore(Protocol):
    def create_report(self, owner: str, analysis: dict, document_ids: list[str], *, action="impact.created") -> dict: ...
    def list_reports(self, user: dict) -> list[dict]: ...
    def get_report(self, report_id: str, user: dict) -> dict: ...
    def review_report(self, report_id: str, decision: str, reviewer: str, note: str) -> dict: ...


def _summary(report: dict) -> dict:
    analysis = report["analysis"]
    return {
        **{column: report[column] for column in SUMMARY_COLUMNS},
        "before_name": analysis["before"]["name"],
        "after_name": analysis["after"]["name"],
        "change_count": len(analysis["changes"]),
    }


class SQLiteImpactReportStore:
    @staticmethod
    def _ensure(db) -> None:
        db.row_factory = sqlite3.Row
        db.execute(
            "CREATE TABLE IF NOT EXISTS impact_reports ("
            "id TEXT PRIMARY KEY, owner TEXT NOT NULL, created_at TEXT NOT NULL, "
            "status TEXT NOT NULL CHECK (status IN ('pending_review','reviewed','changes_requested')), "
            "data TEXT NOT NULL, reviewer TEXT, reviewed_at TEXT, note TEXT)"
        )
        db.execute(
            "CREATE INDEX IF NOT EXISTS impact_reports_by_owner "
            "ON impact_reports (owner, created_at DESC)"
        )

    @staticmethod
    def _decode(row) -> dict:
        report = dict(row)
        report["analysis"] = json.loads(report.pop("data"))
        return report

    def create_report(self, owner, analysis, document_ids, *, action="impact.created"):
        report_id = str(uuid4())
        created_at = datetime.now(timezone.utc).isoformat()
        with transaction() as db:
            self._ensure(db)
            db.execute(
                "INSERT INTO impact_reports (id, owner, created_at, status, data) "
                "VALUES (?, ?, ?, 'pending_review', ?)",
                (report_id, owner, created_at, json.dumps(analysis, ensure_ascii=False)),
            )
            append_audit(db, action, owner, {
                "report_id": report_id,
                "document_ids": document_ids,
                "change_count": len(analysis["changes"]),
            })
        return self.get_report(report_id, {"username": owner, "role": "analyst"})

    def list_reports(self, user):
        with transaction() as db:
            self._ensure(db)
            if user["role"] in {"reviewer", "admin"}:
                rows = db.execute(
                    "SELECT * FROM impact_reports ORDER BY created_at DESC LIMIT 30"
                ).fetchall()
            else:
                rows = db.execute(
                    "SELECT * FROM impact_reports WHERE owner = ? "
                    "ORDER BY created_at DESC LIMIT 30",
                    (user["username"],),
                ).fetchall()
            return [_summary(self._decode(row)) for row in rows]

    def get_report(self, report_id, user):
        with transaction() as db:
            self._ensure(db)
            row = db.execute(
                "SELECT * FROM impact_reports WHERE id = ?", (report_id,),
            ).fetchone()
            if row is None or (row["owner"] != user["username"] and user["role"] not in {"reviewer", "admin"}):
                raise ReviewNotFoundError("Impact report not found.")
            return self._decode(row)

    def review_report(self, report_id, decision, reviewer, note):
        if decision not in DECISIONS:
            raise ValueError("Decision must be 'reviewed' or 'changes_requested'.")
        with transaction() as db:
            self._ensure(db)
            row = db.execute(
                "SELECT status FROM impact_reports WHERE id = ?", (report_id,),
            ).fetchone()
            if row is None:
                raise ReviewNotFoundError("Impact report not found.")
            if row["status"] != "pending_review":
                raise ReviewConflictError("This report already has a review decision.")
            db.execute(
                "UPDATE impact_reports SET status = ?, reviewer = ?, reviewed_at = ?, note = ? "
                "WHERE id = ? AND status = 'pending_review'",
                (decision, reviewer, datetime.now(timezone.utc).isoformat(), note, report_id),
            )
            append_audit(db, f"impact.{decision}", reviewer, {"report_id": report_id})
        return self.get_report(report_id, {"username": reviewer, "role": "reviewer"})


class PostgresImpactReportStore:
    def __init__(self, url: str):
        self.url = url

    def _connect(self):
        try:
            import psycopg
            from psycopg.rows import dict_row
        except ImportError as error:
            raise RuntimeError(
                "psycopg is required for the Postgres impact-report store. "
                "Install backend/requirements-scaling.txt."
            ) from error
        return psycopg.connect(self.url, row_factory=dict_row)

    @staticmethod
    def _decode(row: dict) -> dict:
        report = dict(row)
        report["analysis"] = report.pop("data")
        return report

    def create_report(self, owner, analysis, document_ids, *, action="impact.created"):
        from psycopg.types.json import Jsonb

        report_id = str(uuid4())
        created_at = datetime.now(timezone.utc)
        with self._connect() as connection:
            connection.execute(
                "INSERT INTO impact_reports (id, owner, created_at, status, data) "
                "VALUES (%s, %s, %s, 'pending_review', %s)",
                (report_id, owner, created_at, Jsonb(analysis)),
            )
            connection.execute(
                "INSERT INTO audit_events (id, \"timestamp\", action, username, details) "
                "VALUES (%s, %s, %s, %s, %s)",
                (str(uuid4()), created_at, action, owner, Jsonb({
                    "report_id": report_id,
                    "document_ids": document_ids,
                    "change_count": len(analysis["changes"]),
                })),
            )
        return self.get_report(report_id, {"username": owner, "role": "analyst"})

    def list_reports(self, user):
        with self._connect() as connection:
            if user["role"] in {"reviewer", "admin"}:
                rows = connection.execute(
                    "SELECT * FROM impact_reports ORDER BY created_at DESC LIMIT 30"
                ).fetchall()
            else:
                rows = connection.execute(
                    "SELECT * FROM impact_reports WHERE owner = %s "
                    "ORDER BY created_at DESC LIMIT 30",
                    (user["username"],),
                ).fetchall()
        return [_summary(self._decode(row)) for row in rows]

    def get_report(self, report_id, user):
        with self._connect() as connection:
            row = connection.execute(
                "SELECT * FROM impact_reports WHERE id = %s", (report_id,),
            ).fetchone()
        if row is None or (row["owner"] != user["username"] and user["role"] not in {"reviewer", "admin"}):
            raise ReviewNotFoundError("Impact report not found.")
        return self._decode(row)

    def review_report(self, report_id, decision, reviewer, note):
        if decision not in DECISIONS:
            raise ValueError("Decision must be 'reviewed' or 'changes_requested'.")
        from psycopg.types.json import Jsonb

        reviewed_at = datetime.now(timezone.utc)
        with self._connect() as connection:
            row = connection.execute(
                "SELECT status FROM impact_reports WHERE id = %s FOR UPDATE", (report_id,),
            ).fetchone()
            if row is None:
                raise ReviewNotFoundError("Impact report not found.")
            if row["status"] != "pending_review":
                raise ReviewConflictError("This report already has a review decision.")
            connection.execute(
                "UPDATE impact_reports SET status = %s, reviewer = %s, reviewed_at = %s, note = %s "
                "WHERE id = %s AND status = 'pending_review'",
                (decision, reviewer, reviewed_at, note, report_id),
            )
            connection.execute(
                "INSERT INTO audit_events (id, \"timestamp\", action, username, details) "
                "VALUES (%s, %s, %s, %s, %s)",
                (str(uuid4()), reviewed_at, f"impact.{decision}", reviewer,
                 Jsonb({"report_id": report_id})),
            )
        return self.get_report(report_id, {"username": reviewer, "role": "reviewer"})
