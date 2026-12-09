"""Contract tests for control/obligation review stores.

The SQLite adapter is the shipped behaviour. The Postgres adapter runs against
the Step 4a schema and proves decision+audit atomicity at application level.
"""

import os
import unittest
from datetime import datetime, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from app.core import workspace_store
from app.services import audit_trail, control_review
from app.services.core_review_store import (
    PostgresReviewStore,
    ReviewConflictError,
    ReviewNotFoundError,
    SQLiteReviewStore,
)


POSTGRES_URL = os.environ.get("COMPLIANCE_TEST_POSTGRES_URL", "")
SCHEMA_PATH = Path(__file__).resolve().parents[2] / "deploy" / "scaling" / "postgres" / "core.sql"
OBLIGATION_DDL = """
CREATE TABLE IF NOT EXISTS obligation_reports (
    id TEXT PRIMARY KEY, owner TEXT NOT NULL, created_at TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'pending_review'
        CHECK (status IN ('pending_review','accepted','changes_requested')),
    document_count INTEGER NOT NULL, obligation_count INTEGER NOT NULL,
    conflict_count INTEGER NOT NULL, high_priority_test_count INTEGER NOT NULL,
    data TEXT NOT NULL, reviewer TEXT, reviewed_at TEXT, note TEXT
)
"""


class ReviewStoreContract:
    store = None

    def make_store(self):
        raise NotImplementedError

    def reset(self):
        raise NotImplementedError

    def seed_control(self, control_id: str):
        raise NotImplementedError

    def seed_obligation(self, report_id: str):
        raise NotImplementedError

    def audit_entries(self) -> list[dict]:
        raise NotImplementedError

    def setUp(self):
        self.store = self.make_store()
        self.reset()
        self.control_id = self.seed_control("control-1")
        self.report_id = self.seed_obligation("report-1")

    def test_control_review_writes_decision_and_audit(self):
        result = self.store.review_control(self.control_id, "approved", "reviewer", "Looks good")
        self.assertEqual(result["status"], "approved")
        self.assertEqual(result["reviewer"], "reviewer")
        self.assertEqual(result["review_note"], "Looks good")
        entries = self.audit_entries()
        self.assertEqual(len(entries), 1)
        self.assertEqual(entries[0]["action"], "control.approved")
        self.assertEqual(entries[0]["details"]["control_id"], self.control_id)

    def test_control_second_review_conflicts_without_audit(self):
        self.store.review_control(self.control_id, "approved", "reviewer", "Looks good")
        before = len(self.audit_entries())
        with self.assertRaises(ReviewConflictError):
            self.store.review_control(self.control_id, "rejected", "reviewer", "Changed mind")
        self.assertEqual(len(self.audit_entries()), before)

    def test_control_missing_record(self):
        with self.assertRaises(ReviewNotFoundError):
            self.store.review_control("missing", "approved", "reviewer", "note")

    def test_control_invalid_decision(self):
        with self.assertRaises(ValueError):
            self.store.review_control(self.control_id, "maybe", "reviewer", "note")

    def test_obligation_review_writes_decision_and_audit(self):
        result = self.store.review_obligation(self.report_id, "accepted", "reviewer", "Reviewed")
        self.assertEqual(result["status"], "accepted")
        self.assertEqual(result["reviewer"], "reviewer")
        entries = self.audit_entries()
        self.assertEqual(len(entries), 1)
        self.assertEqual(entries[0]["action"], "obligations.reviewed")
        self.assertEqual(entries[0]["details"]["report_id"], self.report_id)

    def test_obligation_second_review_conflicts_without_audit(self):
        self.store.review_obligation(self.report_id, "accepted", "reviewer", "Reviewed")
        before = len(self.audit_entries())
        with self.assertRaises(ReviewConflictError):
            self.store.review_obligation(self.report_id, "changes_requested", "reviewer", "Again")
        self.assertEqual(len(self.audit_entries()), before)

    def test_obligation_missing_record(self):
        with self.assertRaises(ReviewNotFoundError):
            self.store.review_obligation("missing", "accepted", "reviewer", "note")


class SQLiteReviewStoreTests(ReviewStoreContract, unittest.TestCase):
    def make_store(self):
        self.directory = Path(self.enterContext(TemporaryDirectory()))
        self.enterContext(
            patch.object(workspace_store, "DATABASE_PATH", self.directory / "state.sqlite3")
        )
        self.enterContext(patch.object(audit_trail, "AUDIT_FILE", self.directory / "audit.json"))
        workspace_store.initialize_database()
        return SQLiteReviewStore()

    def reset(self):
        with workspace_store.transaction() as db:
            audit_trail.prepare_audit(db)
            control_review._ensure(db)
            db.execute(OBLIGATION_DDL)
            for table in ("audit_events", "control_reviews", "obligation_reports"):
                db.execute(f"DELETE FROM {table}")

    def seed_control(self, control_id: str):
        added = control_review.save_pending_controls([{
            "control_name": "Access review",
            "evidence": "Quarterly review",
            "recommendation": "Review access",
        }], "seed")
        return added[0]["id"]

    def seed_obligation(self, report_id: str):
        with workspace_store.transaction() as db:
            db.execute(
                "INSERT INTO obligation_reports "
                "(id, owner, created_at, status, document_count, obligation_count, "
                "conflict_count, high_priority_test_count, data) "
                "VALUES (?, 'reviewer', ?, 'pending_review', 1, 1, 0, 0, '{}')",
                (report_id, datetime.now(timezone.utc).isoformat()),
            )
        return report_id

    def audit_entries(self):
        return audit_trail.list_audit_entries(100)


def _postgres_available() -> bool:
    if not POSTGRES_URL:
        return False
    try:
        import psycopg

        with psycopg.connect(POSTGRES_URL) as connection:
            connection.execute("SELECT 1")
    except Exception:
        return False
    return True


@unittest.skipUnless(_postgres_available(), "set COMPLIANCE_TEST_POSTGRES_URL and install requirements-scaling")
class PostgresReviewStoreTests(ReviewStoreContract, unittest.TestCase):
    def make_store(self):
        import psycopg

        with psycopg.connect(POSTGRES_URL) as connection:
            connection.execute(SCHEMA_PATH.read_text(encoding="utf-8"))
        return PostgresReviewStore(POSTGRES_URL)

    def reset(self):
        import psycopg

        with psycopg.connect(POSTGRES_URL) as connection:
            connection.execute(
                "TRUNCATE audit_events, control_reviews, obligation_reports RESTART IDENTITY"
            )

    def seed_control(self, control_id: str):
        import psycopg

        with psycopg.connect(POSTGRES_URL) as connection:
            connection.execute(
                "INSERT INTO control_reviews "
                "(id, control_name, evidence, recommendation, status, created_at) "
                "VALUES (%s, 'Access review', 'Quarterly review', 'Review access', "
                "'pending_review', now())",
                (control_id,),
            )
        return control_id

    def seed_obligation(self, report_id: str):
        import psycopg

        with psycopg.connect(POSTGRES_URL) as connection:
            connection.execute(
                "INSERT INTO obligation_reports "
                "(id, owner, created_at, status, document_count, obligation_count, "
                "conflict_count, high_priority_test_count, data) "
                "VALUES (%s, 'reviewer', now(), 'pending_review', 1, 1, 0, 0, '{}'::jsonb)",
                (report_id,),
            )
        return report_id

    def audit_entries(self):
        import psycopg
        from psycopg.rows import dict_row

        with psycopg.connect(POSTGRES_URL, row_factory=dict_row) as connection:
            return connection.execute(
                "SELECT action, details FROM audit_events ORDER BY sequence"
            ).fetchall()


if __name__ == "__main__":
    unittest.main()
