"""Contract tests for evidence-investigation persistence and API wiring."""

import os
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from app.api.evidence_investigations import (
    Disposition,
    InvestigationRequest,
    create_investigation,
    dispose,
)
from app.core import workspace_store
from app.services import audit_trail
from app.services.core_review_store import ReviewConflictError, ReviewNotFoundError
from app.services.evidence_investigation_store import (
    PostgresEvidenceInvestigationStore,
    SQLiteEvidenceInvestigationStore,
)


POSTGRES_URL = os.environ.get("COMPLIANCE_TEST_POSTGRES_URL", "")
SCHEMA_PATH = Path(__file__).resolve().parents[2] / "deploy" / "scaling" / "postgres" / "core.sql"
ANALYSIS = {
    "finding": "supported",
    "evidence": [{"quote": "Synthetic evidence", "relation": "supports"}],
}


class EvidenceStoreContract:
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
        report = self.store.create_investigation(
            "alice", "Synthetic claim for testing.", ANALYSIS, ["doc-1"],
        )
        self.assertEqual(report["owner"], "alice")
        self.assertEqual(report["finding"], "supported")
        self.assertEqual(report["analysis"]["evidence"][0]["quote"], "Synthetic evidence")
        listed = self.store.list_investigations({"username": "alice", "role": "analyst"})
        self.assertEqual([item["id"] for item in listed], [report["id"]])
        with self.assertRaises(ReviewNotFoundError):
            self.store.get_investigation(report["id"], {"username": "bob", "role": "analyst"})
        self.assertEqual(
            self.store.get_investigation(
                report["id"], {"username": "reviewer", "role": "reviewer"},
            )["id"],
            report["id"],
        )

    def test_review_conflict_and_audit(self):
        report = self.store.create_investigation(
            "alice", "Synthetic claim for testing.", ANALYSIS, ["doc-1"],
        )
        reviewed = self.store.review_investigation(
            report["id"], "supported", "reviewer", "Verified.",
        )
        self.assertEqual(reviewed["decision"], "supported")
        self.assertEqual(reviewed["reviewer"], "reviewer")
        with self.assertRaises(ReviewConflictError):
            self.store.review_investigation(
                report["id"], "contradicted", "reviewer", "Again.",
            )
        self.assertEqual(
            self.audit_actions(),
            ["investigation.created", "investigation.reviewed"],
        )

    def test_missing_report(self):
        with self.assertRaises(ReviewNotFoundError):
            self.store.get_investigation("missing", {"username": "alice", "role": "analyst"})


class SQLiteEvidenceStoreTests(EvidenceStoreContract, unittest.TestCase):
    def make_store(self):
        self.directory = Path(self.enterContext(TemporaryDirectory()))
        self.enterContext(
            patch.object(workspace_store, "DATABASE_PATH", self.directory / "state.sqlite3")
        )
        self.enterContext(patch.object(audit_trail, "AUDIT_FILE", self.directory / "audit.json"))
        workspace_store.initialize_database()
        return SQLiteEvidenceInvestigationStore()

    def reset(self):
        with workspace_store.transaction() as db:
            SQLiteEvidenceInvestigationStore._ensure(db)
            audit_trail.prepare_audit(db)
            db.execute("DELETE FROM evidence_investigations")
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
class PostgresEvidenceStoreTests(EvidenceStoreContract, unittest.TestCase):
    def make_store(self):
        import psycopg

        with psycopg.connect(POSTGRES_URL) as connection:
            connection.execute(SCHEMA_PATH.read_text(encoding="utf-8"))
        return PostgresEvidenceInvestigationStore(POSTGRES_URL)

    def reset(self):
        import psycopg

        with psycopg.connect(POSTGRES_URL) as connection:
            connection.execute(
                "TRUNCATE evidence_investigations, audit_events RESTART IDENTITY"
            )

    def audit_actions(self):
        import psycopg

        with psycopg.connect(POSTGRES_URL) as connection:
            rows = connection.execute(
                "SELECT action FROM audit_events ORDER BY sequence"
            ).fetchall()
        return [row[0] for row in rows]


@unittest.skipUnless(_postgres_available(), "set COMPLIANCE_TEST_POSTGRES_URL and install requirements-scaling")
class EvidenceApiWiringTests(unittest.TestCase):
    def setUp(self):
        self.directory = Path(self.enterContext(TemporaryDirectory()))
        self.source = self.directory / "evidence.txt"
        self.source.write_text("Synthetic evidence", encoding="utf-8")
        import psycopg

        with psycopg.connect(POSTGRES_URL) as connection:
            connection.execute(SCHEMA_PATH.read_text(encoding="utf-8"))
            connection.execute(
                "TRUNCATE evidence_investigations, audit_events RESTART IDENTITY"
            )

    def test_switch_routes_evidence_api_to_postgres(self):
        request = InvestigationRequest(
            claim="Synthetic claim for testing.",
            period_start="2026-01-01",
            period_end="2026-01-31",
            sources=[{"document_id": "doc-1"}],
        )
        records = [{
            "id": "doc-1",
            "original_filename": "evidence.txt",
            "extracted_text_path": str(self.source),
        }]
        with patch(
            "app.api.evidence_investigations.list_documents", return_value=records,
        ), patch(
            "app.api.evidence_investigations.investigate", return_value=ANALYSIS,
        ), patch(
            "app.services.storage.backend", return_value="postgres",
        ), patch(
            "app.services.storage.postgres_url", return_value=POSTGRES_URL,
        ):
            report = create_investigation(request, {"username": "alice", "role": "analyst"})
            reviewed = dispose(
                Disposition(decision="supported", note="Verified in Postgres."),
                report["id"],
                {"username": "reviewer", "role": "reviewer"},
            )
        self.assertEqual(reviewed["decision"], "supported")
        import psycopg

        with psycopg.connect(POSTGRES_URL) as connection:
            self.assertEqual(
                connection.execute(
                    "SELECT COUNT(*) FROM evidence_investigations"
                ).fetchone()[0],
                1,
            )
            actions = [
                row[0] for row in connection.execute(
                    "SELECT action FROM audit_events ORDER BY sequence"
                ).fetchall()
            ]
        self.assertEqual(
            actions, ["investigation.created", "investigation.reviewed"],
        )


if __name__ == "__main__":
    unittest.main()
