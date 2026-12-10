"""Contract tests for impact-report persistence."""

import os
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from app.api.change_impact import AnalysisRequest, ReviewRequest, create_report, review_report
from app.core import workspace_store
from app.services import audit_trail
from app.services.core_review_store import ReviewConflictError, ReviewNotFoundError
from app.services.impact_report_store import (
    PostgresImpactReportStore,
    SQLiteImpactReportStore,
)


POSTGRES_URL = os.environ.get("COMPLIANCE_TEST_POSTGRES_URL", "")
SCHEMA_PATH = Path(__file__).resolve().parents[2] / "deploy" / "scaling" / "postgres" / "core.sql"
ANALYSIS = {
    "before": {"name": "old.txt"},
    "after": {"name": "new.txt"},
    "changes": [{"kind": "deadline", "evidence": [{"quote": "24 hours"}]}],
}


class ImpactReportStoreContract:
    store = None

    def make_store(self):
        raise NotImplementedError

    def reset(self):
        raise NotImplementedError

    def audit_actions(self):
        raise NotImplementedError

    def setUp(self):
        self.store = self.make_store()
        self.reset()

    def test_create_list_get_and_visibility(self):
        report = self.store.create_report("alice", ANALYSIS, ["old", "new"])
        self.assertEqual(report["owner"], "alice")
        self.assertEqual(report["status"], "pending_review")
        self.assertEqual(report["analysis"]["changes"][0]["kind"], "deadline")
        listed = self.store.list_reports({"username": "alice", "role": "analyst"})
        self.assertEqual(listed[0]["before_name"], "old.txt")
        self.assertEqual(listed[0]["change_count"], 1)
        with self.assertRaises(ReviewNotFoundError):
            self.store.get_report(report["id"], {"username": "bob", "role": "analyst"})
        self.assertEqual(
            self.store.get_report(report["id"], {"username": "reviewer", "role": "reviewer"})["id"],
            report["id"],
        )

    def test_review_conflict_and_audit(self):
        report = self.store.create_report("alice", ANALYSIS, ["old", "new"])
        reviewed = self.store.review_report(report["id"], "reviewed", "reviewer", "Checked")
        self.assertEqual(reviewed["status"], "reviewed")
        self.assertEqual(reviewed["reviewer"], "reviewer")
        with self.assertRaises(ReviewConflictError):
            self.store.review_report(report["id"], "changes_requested", "reviewer", "Again")
        self.assertEqual(self.audit_actions(), ["impact.created", "impact.reviewed"])

    def test_missing_report(self):
        with self.assertRaises(ReviewNotFoundError):
            self.store.get_report("missing", {"username": "alice", "role": "analyst"})


class SQLiteImpactReportStoreTests(ImpactReportStoreContract, unittest.TestCase):
    def make_store(self):
        self.directory = Path(self.enterContext(TemporaryDirectory()))
        self.enterContext(
            patch.object(workspace_store, "DATABASE_PATH", self.directory / "state.sqlite3")
        )
        self.enterContext(patch.object(audit_trail, "AUDIT_FILE", self.directory / "audit.json"))
        workspace_store.initialize_database()
        return SQLiteImpactReportStore()

    def reset(self):
        with workspace_store.transaction() as db:
            SQLiteImpactReportStore._ensure(db)
            audit_trail.prepare_audit(db)
            db.execute("DELETE FROM impact_reports")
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
class PostgresImpactReportStoreTests(ImpactReportStoreContract, unittest.TestCase):
    def make_store(self):
        import psycopg

        with psycopg.connect(POSTGRES_URL) as connection:
            connection.execute(SCHEMA_PATH.read_text(encoding="utf-8"))
        return PostgresImpactReportStore(POSTGRES_URL)

    def reset(self):
        import psycopg

        with psycopg.connect(POSTGRES_URL) as connection:
            connection.execute("TRUNCATE impact_reports, audit_events RESTART IDENTITY")

    def audit_actions(self):
        import psycopg

        with psycopg.connect(POSTGRES_URL) as connection:
            rows = connection.execute(
                "SELECT action FROM audit_events ORDER BY sequence"
            ).fetchall()
        return [row[0] for row in rows]


@unittest.skipUnless(_postgres_available(), "set COMPLIANCE_TEST_POSTGRES_URL and install requirements-scaling")
class ImpactApiWiringTests(unittest.TestCase):
    def setUp(self):
        self.directory = Path(self.enterContext(TemporaryDirectory()))
        self.records = []
        for identifier, text in (
            ("old", "Vendors must report a confirmed data breach within 72 hours."),
            ("new", "Vendors must report a confirmed data breach within 24 hours."),
            ("policy", "Vendors must report a confirmed data breach within 72 hours."),
        ):
            path = self.directory / f"{identifier}.txt"
            path.write_text(text, encoding="utf-8")
            self.records.append({
                "id": identifier,
                "original_filename": path.name,
                "extracted_text_path": str(path),
            })
        import psycopg

        with psycopg.connect(POSTGRES_URL) as connection:
            connection.execute(SCHEMA_PATH.read_text(encoding="utf-8"))
            connection.execute("TRUNCATE impact_reports, audit_events RESTART IDENTITY")

    def test_switch_routes_change_impact_api_to_postgres(self):
        request = AnalysisRequest(
            before_id="old", after_id="new", policy_ids=["policy"],
        )
        with patch("app.api.change_impact.list_documents", return_value=self.records), patch(
            "app.services.storage.backend", return_value="postgres",
        ), patch("app.services.storage.postgres_url", return_value=POSTGRES_URL):
            created = create_report(request, {"username": "alice", "role": "analyst"})
            self.assertEqual(created["status"], "pending_review")
            reviewed = review_report(
                ReviewRequest(decision="reviewed", note="Reviewed in Postgres."),
                created["id"],
                {"username": "reviewer", "role": "reviewer"},
            )
        self.assertEqual(reviewed["status"], "reviewed")
        self.assertEqual(reviewed["reviewer"], "reviewer")
        import psycopg

        with psycopg.connect(POSTGRES_URL) as connection:
            self.assertEqual(
                connection.execute("SELECT COUNT(*) FROM impact_reports").fetchone()[0], 1,
            )
            actions = [
                row[0] for row in connection.execute(
                    "SELECT action FROM audit_events ORDER BY sequence"
                ).fetchall()
            ]
        self.assertEqual(actions, ["impact.created", "impact.reviewed"])


if __name__ == "__main__":
    unittest.main()
