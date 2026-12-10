"""Obligation-report persistence contract for the multi-replica branch.

SQLite mirrors the shipped API SQL. Postgres uses the core schema. Review
decisions delegate to the already-tested review adapters so decision+audit
atomicity stays in one place. Not wired yet.
"""

from __future__ import annotations

import json
from datetime import datetime, timezone
from typing import Protocol
from uuid import uuid4

from app.core.workspace_store import transaction
from app.services.audit_trail import append_audit
from app.services.core_review_store import (
    PostgresReviewStore,
    ReviewNotFoundError,
    SQLiteReviewStore,
)


SUMMARY_COLUMNS = (
    "id", "owner", "created_at", "status", "document_count", "obligation_count",
    "conflict_count", "high_priority_test_count", "reviewer", "reviewed_at", "note",
)


class ObligationReportStore(Protocol):
    def create_report(self, owner: str, analysis: dict, document_ids: list[str], *, action="obligations.analyzed") -> dict: ...
    def list_reports(self, user: dict) -> list[dict]: ...
    def get_report(self, report_id: str, user: dict) -> dict: ...
    def review_report(self, report_id: str, decision: str, reviewer: str, note: str) -> dict: ...


class SQLiteObligationReportStore:
    DDL = (
        "CREATE TABLE IF NOT EXISTS obligation_reports ("
        "id TEXT PRIMARY KEY, owner TEXT NOT NULL, created_at TEXT NOT NULL, "
        "status TEXT NOT NULL DEFAULT 'pending_review' "
        "CHECK (status IN ('pending_review','accepted','changes_requested')), "
        "document_count INTEGER NOT NULL, obligation_count INTEGER NOT NULL, "
        "conflict_count INTEGER NOT NULL, high_priority_test_count INTEGER NOT NULL, "
        "data TEXT NOT NULL, reviewer TEXT, reviewed_at TEXT, note TEXT)"
    )

    def _ensure(self, db) -> None:
        db.execute(self.DDL)

    def create_report(self, owner, analysis, document_ids, *, action="obligations.analyzed"):
        summary = analysis["summary"]
        report_id = str(uuid4())
        created_at = datetime.now(timezone.utc).isoformat()
        with transaction() as db:
            self._ensure(db)
            db.execute(
                "INSERT INTO obligation_reports "
                "(id, owner, created_at, document_count, obligation_count, conflict_count, "
                "high_priority_test_count, data) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (report_id, owner, created_at, summary["document_count"],
                 summary["obligation_count"], summary["conflict_count"],
                 summary["high_priority_test_count"], json.dumps(analysis, ensure_ascii=False)),
            )
            append_audit(db, action, owner, {
                "report_id": report_id, "document_ids": document_ids,
                "obligation_count": summary["obligation_count"],
                "conflict_count": summary["conflict_count"],
            })
        return self.get_report(report_id, {"username": owner, "role": "analyst"})

    def list_reports(self, user):
        with transaction() as db:
            self._ensure(db)
            if user["role"] in {"reviewer", "admin"}:
                rows = db.execute(
                    f"SELECT {', '.join(SUMMARY_COLUMNS)} FROM obligation_reports "
                    "ORDER BY created_at DESC, id LIMIT 50"
                ).fetchall()
            else:
                rows = db.execute(
                    f"SELECT {', '.join(SUMMARY_COLUMNS)} FROM obligation_reports "
                    "WHERE owner = ? ORDER BY created_at DESC, id LIMIT 50",
                    (user["username"],),
                ).fetchall()
        return [dict(zip(SUMMARY_COLUMNS, row)) for row in rows]

    def get_report(self, report_id, user):
        with transaction() as db:
            self._ensure(db)
            row = db.execute(
                "SELECT * FROM obligation_reports WHERE id = ?", (report_id,),
            ).fetchone()
            if row is None:
                raise ReviewNotFoundError("Obligation report not found.")
            record = dict(zip(("id", "owner", "created_at", "status", "document_count",
                              "obligation_count", "conflict_count", "high_priority_test_count",
                              "data", "reviewer", "reviewed_at", "note"), row))
            if record["owner"] != user["username"] and user["role"] not in {"reviewer", "admin"}:
                raise ReviewNotFoundError("Obligation report not found.")
            record["analysis"] = json.loads(record.pop("data"))
            return record

    def review_report(self, report_id, decision, reviewer, note):
        SQLiteReviewStore().review_obligation(report_id, decision, reviewer, note)
        return self.get_report(report_id, {"username": reviewer, "role": "reviewer"})


class PostgresObligationReportStore:
    def __init__(self, url: str):
        self.url = url

    def _connect(self):
        try:
            import psycopg
            from psycopg.rows import dict_row
        except ImportError as error:
            raise RuntimeError(
                "psycopg is required for the Postgres obligation store. "
                "Install backend/requirements-scaling.txt."
            ) from error
        return psycopg.connect(self.url, row_factory=dict_row)

    def create_report(self, owner, analysis, document_ids, *, action="obligations.analyzed"):
        from psycopg.types.json import Jsonb

        summary = analysis["summary"]
        report_id = str(uuid4())
        created_at = datetime.now(timezone.utc)
        with self._connect() as connection:
            connection.execute(
                "INSERT INTO obligation_reports "
                "(id, owner, created_at, document_count, obligation_count, conflict_count, "
                "high_priority_test_count, data) VALUES (%s, %s, %s, %s, %s, %s, %s, %s)",
                (report_id, owner, created_at, summary["document_count"],
                 summary["obligation_count"], summary["conflict_count"],
                 summary["high_priority_test_count"], Jsonb(analysis)),
            )
            connection.execute(
                "INSERT INTO audit_events (id, \"timestamp\", action, username, details) "
                "VALUES (%s, %s, %s, %s, %s)",
                (str(uuid4()), datetime.now(timezone.utc), action, owner,
                 Jsonb({"report_id": report_id, "document_ids": document_ids,
                        "obligation_count": summary["obligation_count"],
                        "conflict_count": summary["conflict_count"]})),
            )
        return self.get_report(report_id, {"username": owner, "role": "analyst"})

    def list_reports(self, user):
        with self._connect() as connection:
            if user["role"] in {"reviewer", "admin"}:
                return connection.execute(
                    f"SELECT {', '.join(SUMMARY_COLUMNS)} FROM obligation_reports "
                    "ORDER BY created_at DESC, id LIMIT 50"
                ).fetchall()
            return connection.execute(
                f"SELECT {', '.join(SUMMARY_COLUMNS)} FROM obligation_reports "
                "WHERE owner = %s ORDER BY created_at DESC, id LIMIT 50",
                (user["username"],),
            ).fetchall()

    def get_report(self, report_id, user):
        with self._connect() as connection:
            row = connection.execute(
                "SELECT * FROM obligation_reports WHERE id = %s", (report_id,),
            ).fetchone()
        if row is None or (row["owner"] != user["username"] and user["role"] not in {"reviewer", "admin"}):
            raise ReviewNotFoundError("Obligation report not found.")
        row = dict(row)
        row["analysis"] = row.pop("data")
        return row

    def review_report(self, report_id, decision, reviewer, note):
        PostgresReviewStore(self.url).review_obligation(report_id, decision, reviewer, note)
        return self.get_report(report_id, {"username": reviewer, "role": "reviewer"})
