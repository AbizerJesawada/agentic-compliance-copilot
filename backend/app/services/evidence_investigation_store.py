"""Evidence-investigation persistence for the multi-replica cutover.

SQLite preserves the shipped API SQL. Postgres stores the investigation and its
audit entry in one transaction.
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

DECISIONS = {"supported", "contradicted", "more_evidence_needed"}
SUMMARY_COLUMNS = (
    "id", "owner", "created_at", "claim", "finding", "decision",
    "reviewer", "reviewed_at", "note",
)


class EvidenceInvestigationStore(Protocol):
    def create_investigation(self, owner: str, claim: str, analysis: dict, document_ids: list[str], *, action="investigation.created") -> dict: ...
    def list_investigations(self, user: dict) -> list[dict]: ...
    def get_investigation(self, investigation_id: str, user: dict) -> dict: ...
    def review_investigation(self, investigation_id: str, decision: str, reviewer: str, note: str) -> dict: ...


class SQLiteEvidenceInvestigationStore:
    @staticmethod
    def _ensure(db) -> None:
        db.row_factory = sqlite3.Row
        db.execute(
            "CREATE TABLE IF NOT EXISTS evidence_investigations ("
            "id TEXT PRIMARY KEY, owner TEXT NOT NULL, created_at TEXT NOT NULL, "
            "claim TEXT NOT NULL, finding TEXT NOT NULL, data TEXT NOT NULL, "
            "decision TEXT CHECK (decision IN ('supported','contradicted','more_evidence_needed')), "
            "reviewer TEXT, reviewed_at TEXT, note TEXT)"
        )
        db.execute(
            "CREATE INDEX IF NOT EXISTS investigations_by_owner "
            "ON evidence_investigations(owner, created_at DESC, id)"
        )
        db.execute(
            "CREATE INDEX IF NOT EXISTS investigations_recent "
            "ON evidence_investigations(created_at DESC, id)"
        )

    @staticmethod
    def _decode(row) -> dict:
        report = dict(row)
        report["analysis"] = json.loads(report.pop("data"))
        return report

    def create_investigation(self, owner, claim, analysis, document_ids, *, action="investigation.created"):
        investigation_id = str(uuid4())
        created_at = datetime.now(timezone.utc).isoformat()
        with transaction() as db:
            self._ensure(db)
            db.execute(
                "INSERT INTO evidence_investigations "
                "(id, owner, created_at, claim, finding, data) VALUES (?, ?, ?, ?, ?, ?)",
                (investigation_id, owner, created_at, claim, analysis["finding"],
                 json.dumps(analysis, ensure_ascii=False)),
            )
            append_audit(db, action, owner, {
                "investigation_id": investigation_id,
                "document_ids": document_ids,
                "finding": analysis["finding"],
            })
        return self.get_investigation(
            investigation_id, {"username": owner, "role": "analyst"},
        )

    def list_investigations(self, user):
        with transaction() as db:
            self._ensure(db)
            if user["role"] in {"reviewer", "admin"}:
                rows = db.execute(
                    f"SELECT {', '.join(SUMMARY_COLUMNS)} FROM evidence_investigations "
                    "ORDER BY created_at DESC, id LIMIT 50"
                ).fetchall()
            else:
                rows = db.execute(
                    f"SELECT {', '.join(SUMMARY_COLUMNS)} FROM evidence_investigations "
                    "WHERE owner = ? ORDER BY created_at DESC, id LIMIT 50",
                    (user["username"],),
                ).fetchall()
        return [dict(row) for row in rows]

    def get_investigation(self, investigation_id, user):
        with transaction() as db:
            self._ensure(db)
            row = db.execute(
                "SELECT * FROM evidence_investigations WHERE id = ?", (investigation_id,),
            ).fetchone()
            if row is None or (row["owner"] != user["username"] and user["role"] not in {"reviewer", "admin"}):
                raise ReviewNotFoundError("Investigation not found.")
            return self._decode(row)

    def review_investigation(self, investigation_id, decision, reviewer, note):
        if decision not in DECISIONS:
            raise ValueError("Unsupported investigation decision.")
        with transaction() as db:
            self._ensure(db)
            row = db.execute(
                "SELECT decision FROM evidence_investigations WHERE id = ?",
                (investigation_id,),
            ).fetchone()
            if row is None:
                raise ReviewNotFoundError("Investigation not found.")
            if row["decision"] is not None:
                raise ReviewConflictError("This investigation already has a reviewer decision.")
            db.execute(
                "UPDATE evidence_investigations SET decision = ?, reviewer = ?, "
                "reviewed_at = ?, note = ? WHERE id = ? AND decision IS NULL",
                (decision, reviewer, datetime.now(timezone.utc).isoformat(),
                 note, investigation_id),
            )
            append_audit(db, "investigation.reviewed", reviewer, {
                "investigation_id": investigation_id, "decision": decision,
            })
        return self.get_investigation(
            investigation_id, {"username": reviewer, "role": "reviewer"},
        )


class PostgresEvidenceInvestigationStore:
    def __init__(self, url: str):
        self.url = url

    def _connect(self):
        try:
            import psycopg
            from psycopg.rows import dict_row
        except ImportError as error:
            raise RuntimeError(
                "psycopg is required for the Postgres investigation store. "
                "Install backend/requirements-scaling.txt."
            ) from error
        return psycopg.connect(self.url, row_factory=dict_row)

    @staticmethod
    def _decode(row: dict) -> dict:
        report = dict(row)
        report["analysis"] = report.pop("data")
        return report

    def create_investigation(self, owner, claim, analysis, document_ids, *, action="investigation.created"):
        from psycopg.types.json import Jsonb

        investigation_id = str(uuid4())
        created_at = datetime.now(timezone.utc)
        with self._connect() as connection:
            connection.execute(
                "INSERT INTO evidence_investigations "
                "(id, owner, created_at, claim, finding, data) VALUES (%s, %s, %s, %s, %s, %s)",
                (investigation_id, owner, created_at, claim, analysis["finding"],
                 Jsonb(analysis)),
            )
            connection.execute(
                "INSERT INTO audit_events (id, \"timestamp\", action, username, details) "
                "VALUES (%s, %s, %s, %s, %s)",
                (str(uuid4()), created_at, action, owner, Jsonb({
                    "investigation_id": investigation_id,
                    "document_ids": document_ids,
                    "finding": analysis["finding"],
                })),
            )
        return self.get_investigation(
            investigation_id, {"username": owner, "role": "analyst"},
        )

    def list_investigations(self, user):
        with self._connect() as connection:
            if user["role"] in {"reviewer", "admin"}:
                rows = connection.execute(
                    f"SELECT {', '.join(SUMMARY_COLUMNS)} FROM evidence_investigations "
                    "ORDER BY created_at DESC, id LIMIT 50"
                ).fetchall()
            else:
                rows = connection.execute(
                    f"SELECT {', '.join(SUMMARY_COLUMNS)} FROM evidence_investigations "
                    "WHERE owner = %s ORDER BY created_at DESC, id LIMIT 50",
                    (user["username"],),
                ).fetchall()
        return [dict(row) for row in rows]

    def get_investigation(self, investigation_id, user):
        with self._connect() as connection:
            row = connection.execute(
                "SELECT * FROM evidence_investigations WHERE id = %s", (investigation_id,),
            ).fetchone()
        if row is None or (row["owner"] != user["username"] and user["role"] not in {"reviewer", "admin"}):
            raise ReviewNotFoundError("Investigation not found.")
        return self._decode(row)

    def review_investigation(self, investigation_id, decision, reviewer, note):
        if decision not in DECISIONS:
            raise ValueError("Unsupported investigation decision.")
        from psycopg.types.json import Jsonb

        reviewed_at = datetime.now(timezone.utc)
        with self._connect() as connection:
            row = connection.execute(
                "SELECT decision FROM evidence_investigations WHERE id = %s FOR UPDATE",
                (investigation_id,),
            ).fetchone()
            if row is None:
                raise ReviewNotFoundError("Investigation not found.")
            if row["decision"] is not None:
                raise ReviewConflictError("This investigation already has a reviewer decision.")
            connection.execute(
                "UPDATE evidence_investigations SET decision = %s, reviewer = %s, "
                "reviewed_at = %s, note = %s WHERE id = %s AND decision IS NULL",
                (decision, reviewer, reviewed_at, note, investigation_id),
            )
            connection.execute(
                "INSERT INTO audit_events (id, \"timestamp\", action, username, details) "
                "VALUES (%s, %s, 'investigation.reviewed', %s, %s)",
                (str(uuid4()), reviewed_at, reviewer, Jsonb({
                    "investigation_id": investigation_id, "decision": decision,
                })),
            )
        return self.get_investigation(
            investigation_id, {"username": reviewer, "role": "reviewer"},
        )
