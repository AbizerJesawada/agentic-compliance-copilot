"""Contract tests for obligation-report persistence."""

import os
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from app.core import workspace_store
from app.services import audit_trail
from app.services.core_review_store import ReviewConflictError, ReviewNotFoundError
from app.services.obligation_report_store import (
    PostgresObligationReportStore,
    SQLiteObligationReportStore,
)
from app.api.obligations import (
    AnalysisRequest,
    ReviewRequest,
    analyze_obligations,
    list_obligation_reports,
    review_obligation_report,
)


POSTGRES_URL = os.environ.get("COMPLIANCE_TEST_POSTGRES_URL", "")
SCHEMA_PATH = Path(__file__).resolve().parents[2] / "deploy" / "scaling" / "postgres" / "core.sql"
ANALYSIS = {
    "summary": {
        "document_count": 2,
        "obligation_count": 5,
        "conflict_count": 1,
        "high_priority_test_count": 2,
    },
    "obligations": [],
}


class ObligationReportStoreContract:
    store = None

    def make_store(self):
        raise NotImplementedError

    def reset(self):
        raise NotImplementedError

    def audit_actions(self) -> list[str]:
        raise NotImplementedError

    def setUp(self):
        self.store = self.make_store()
        self.reset()
        self.report = self.store.create_report("alice", ANALYSIS, ["doc-1", "doc-2"])

    def test_create_list_and_get(self):
        self.assertEqual(self.report["status"], "pending_review")
        self.assertEqual(self.report["analysis"]["summary"]["obligation_count"], 5)
        listed = self.store.list_reports({"username": "alice", "role": "analyst"})
        self.assertEqual([item["id"] for item in listed], [self.report["id"]])
        self.assertNotIn("analysis", listed[0])
        fetched = self.store.get_report(self.report["id"], {"username": "alice", "role": "analyst"})
        self.assertEqual(fetched["analysis"]["summary"]["conflict_count"], 1)

    def test_owner_and_reviewer_visibility(self):
        with self.assertRaises(ReviewNotFoundError):
            self.store.get_report(self.report["id"], {"username": "bob", "role": "analyst"})
        self.assertEqual(
            self.store.get_report(self.report["id"], {"username": "reviewer", "role": "reviewer"})["id"],
            self.report["id"],
        )
        self.assertEqual(self.store.list_reports({"username": "bob", "role": "analyst"}), [])
        self.assertEqual(len(self.store.list_reports({"username": "reviewer", "role": "reviewer"})), 1)

    def test_review_writes_audit_and_conflicts(self):
        reviewed = self.store.review_report(self.report["id"], "accepted", "reviewer", "Reviewed")
        self.assertEqual(reviewed["status"], "accepted")
        self.assertEqual(reviewed["reviewer"], "reviewer")
        with self.assertRaises(ReviewConflictError):
            self.store.review_report(self.report["id"], "changes_requested", "reviewer", "Again")
        self.assertEqual(
            self.audit_actions(), ["obligations.analyzed", "obligations.reviewed"]
        )

    def test_missing_report(self):
        with self.assertRaises(ReviewNotFoundError):
            self.store.get_report("missing", {"username": "alice", "role": "analyst"})


class SQLiteObligationReportStoreTests(ObligationReportStoreContract, unittest.TestCase):
    def make_store(self):
        self.directory = Path(self.enterContext(TemporaryDirectory()))
        self.enterContext(
            patch.object(workspace_store, "DATABASE_PATH", self.directory / "state.sqlite3")
        )
        self.enterContext(patch.object(audit_trail, "AUDIT_FILE", self.directory / "audit.json"))
        workspace_store.initialize_database()
        return SQLiteObligationReportStore()

    def reset(self):
        with workspace_store.transaction() as db:
            db.execute(SQLiteObligationReportStore.DDL)
            audit_trail.prepare_audit(db)
            db.execute("DELETE FROM obligation_reports")
            db.execute("DELETE FROM audit_events")

    def audit_actions(self):
        return [entry["action"] for entry in reversed(audit_trail.list_audit_entries(100))]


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
class PostgresObligationReportStoreTests(ObligationReportStoreContract, unittest.TestCase):
    def make_store(self):
        import psycopg

        with psycopg.connect(POSTGRES_URL) as connection:
            connection.execute(SCHEMA_PATH.read_text(encoding="utf-8"))
        return PostgresObligationReportStore(POSTGRES_URL)

    def reset(self):
        import psycopg

        with psycopg.connect(POSTGRES_URL) as connection:
            connection.execute("TRUNCATE obligation_reports, audit_events RESTART IDENTITY")

    def audit_actions(self):
        import psycopg

        with psycopg.connect(POSTGRES_URL) as connection:
            rows = connection.execute("SELECT action FROM audit_events ORDER BY sequence").fetchall()
        return [row[0] for row in rows]


@unittest.skipUnless(_postgres_available(), "set COMPLIANCE_TEST_POSTGRES_URL and install requirements-scaling")
class ObligationApiWiringTests(unittest.TestCase):
    def setUp(self):
        import psycopg

        with psycopg.connect(POSTGRES_URL) as connection:
            connection.execute(SCHEMA_PATH.read_text(encoding="utf-8"))
            connection.execute("TRUNCATE obligation_reports, audit_events RESTART IDENTITY")

    def test_switch_routes_obligation_api_to_postgres(self):
        with patch(
            "app.api.obligations.list_documents",
            return_value=[{"id": "doc-1"}],
        ), patch(
            "app.api.obligations.read_document",
            return_value={"id": "doc-1", "name": "doc.txt", "text": "Synthetic"},
        ), patch(
            "app.api.obligations.build_obligation_graph",
            return_value=ANALYSIS,
        ), patch(
            "app.services.storage.backend", return_value="postgres",
        ), patch(
            "app.services.storage.postgres_url", return_value=POSTGRES_URL,
        ):
            report = analyze_obligations(
                AnalysisRequest(document_ids=["doc-1"]),
                {"username": "alice", "role": "analyst"},
            )
            self.assertEqual(report["status"], "pending_review")
            self.assertEqual(
                [item["id"] for item in list_obligation_reports(
                    {"username": "alice", "role": "analyst"},
                )["reports"]],
                [report["id"]],
            )
            reviewed = review_obligation_report(
                report["id"],
                ReviewRequest(decision="accepted", note="Reviewed."),
                {"username": "reviewer", "role": "reviewer"},
            )
        self.assertEqual(reviewed["status"], "accepted")
        import psycopg

        with psycopg.connect(POSTGRES_URL) as connection:
            self.assertEqual(
                connection.execute("SELECT COUNT(*) FROM obligation_reports").fetchone()[0], 1,
            )
            actions = [
                row[0] for row in connection.execute(
                    "SELECT action FROM audit_events ORDER BY sequence"
                ).fetchall()
            ]
        self.assertEqual(actions, ["obligations.analyzed", "obligations.reviewed"])


if __name__ == "__main__":
    unittest.main()
