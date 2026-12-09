"""Tests for the one-shot SQLite-to-Postgres relational migration."""

import os
import sqlite3
import unittest
from contextlib import closing
from datetime import datetime, timedelta, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from app.core import workspace_store
from app.services import audit_trail, control_review, document_registry, user_feedback
from app.services.agent_run_store import SQLiteAgentRunStore
from app.services.assurance_record_store import SQLiteAssuranceRecordStore
from app.services.auth_store import SQLiteIdentityStore
from app.services.control_monitoring_store import SQLiteControlMonitoringStore
from app.services.document_job_store import SQLiteDocumentJobStore
from app.services.document_registry_store import SQLiteDocumentRegistry
from app.services.evidence_investigation_store import SQLiteEvidenceInvestigationStore
from app.services.impact_report_store import SQLiteImpactReportStore
from app.services.messaging_store import SQLiteMessagingStore
from app.services.obligation_report_store import SQLiteObligationReportStore
from app.services.postgres_migration import SPECS, migrate_relational_state
from app.services.risk_report_store import SQLiteRiskReportStore


POSTGRES_URL = os.environ.get("COMPLIANCE_TEST_POSTGRES_URL", "")
ANALYSIS = {
    "summary": {
        "document_count": 1,
        "obligation_count": 2,
        "conflict_count": 0,
        "high_priority_test_count": 1,
    },
    "obligations": [{"id": "o-1", "title": "Synthetic obligation"}],
}
AGENT_RESULT = {
    "verdict": "supports",
    "sufficiency": {"score": 0.8},
    "requires_review": True,
    "steps": 3,
    "termination": "sufficient",
    "elapsed_ms": 12.5,
    "trace": [],
}
RISK = {
    "risk_level": "high",
    "risk_score": 0.8,
    "risk_summary": "Synthetic risk",
    "signals": [{"rule": "test"}],
}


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
class RelationalMigrationTests(unittest.TestCase):
    def setUp(self):
        self.directory = Path(self.enterContext(TemporaryDirectory()))
        self.users_file = self.directory / "users.json"
        self.enterContext(
            patch.object(workspace_store, "DATABASE_PATH", self.directory / "state.sqlite3")
        )
        self.enterContext(
            patch.object(document_registry, "REGISTRY_FILE", self.directory / "documents.json")
        )
        self.enterContext(patch.object(audit_trail, "AUDIT_FILE", self.directory / "audit.json"))
        self.enterContext(
            patch.object(control_review, "REVIEW_QUEUE_FILE", self.directory / "controls.json")
        )
        self.enterContext(
            patch.object(user_feedback, "FEEDBACK_FILE_PATH", self.directory / "feedback.json")
        )
        workspace_store.initialize_database()
        self._seed_source()

    def _seed_source(self):
        SQLiteIdentityStore(self.users_file).save_users([
            {"username": "bob", "role": "reviewer", "password_hash": "b"},
            {"username": "alice", "role": "analyst", "password_hash": "a"},
        ])
        SQLiteDocumentRegistry().register_document(
            "policy.txt", "saved.txt",
            Path("/synthetic/saved.txt"), Path("/synthetic/saved.txt"),
            Path("/synthetic/chunks.json"), 10, 100, "alice",
        )
        control_review.save_pending_controls([{
            "control_name": "Access review",
            "evidence": "Quarterly review",
            "recommendation": "Review access",
            "source": {"file": "policy.txt"},
        }], "seed query")
        SQLiteObligationReportStore().create_report("alice", ANALYSIS, ["doc-1"])
        SQLiteImpactReportStore().create_report("alice", {
            "before": {"name": "old.txt"},
            "after": {"name": "new.txt"},
            "changes": [{"kind": "deadline", "evidence": [{"quote": "24 hours"}]}],
        }, ["doc-1", "doc-2"])
        SQLiteEvidenceInvestigationStore().create_investigation("alice", "Synthetic claim.", {
            "finding": "supported",
            "evidence": [{"quote": "Synthetic evidence"}],
        }, ["doc-1"])
        monitoring = SQLiteControlMonitoringStore()
        monitor = monitoring.create_monitor(
            "Access review", "investigation-1", None, 30, "alice",
        )
        monitoring.open_remediation(
            monitor["id"], "Repair the process",
            (datetime.now(timezone.utc) + timedelta(days=7)).date(), "alice",
        )
        now = datetime.now(timezone.utc)
        monitoring.claim_scan("seed-lease", now + timedelta(minutes=10), now)
        monitoring.complete_scan(
            "seed-lease", now + timedelta(minutes=5),
            {(monitor["id"], "doc-1", "missing")},
        )
        messaging = SQLiteMessagingStore()
        messaging.save_conversation_turn("session-1", "Question", "Answer", "alice")
        messaging.save_answer_feedback("session-1", "Question", True, "alice", "useful")
        SQLiteAssuranceRecordStore().create_record(
            "exception", "alice", {"scope": "vendor"}, "exception.created",
        )
        SQLiteAgentRunStore().create_run("alice", "Check the claim", AGENT_RESULT)
        SQLiteRiskReportStore().save(RISK, "alice")
        SQLiteDocumentJobStore().create_job("alice", "upload", {"path": "synthetic.txt"})

    def _source_audit_actions(self):
        with closing(sqlite3.connect(workspace_store.DATABASE_PATH)) as connection:
            return [
                row[0] for row in connection.execute(
                    "SELECT action FROM audit_events ORDER BY sequence"
                )
            ]

    def test_migrates_relational_state_and_verifies_checksums(self):
        expected_users = [
            {"username": "alice", "role": "analyst", "password_hash": "a"},
            {"username": "bob", "role": "reviewer", "password_hash": "b"},
        ]
        report = migrate_relational_state(
            postgres_url=POSTGRES_URL,
            source_database=workspace_store.DATABASE_PATH,
            users_file=self.users_file,
        )
        self.assertEqual(set(report["tables"]), set(SPECS))
        self.assertTrue(report["tables"]["users"]["rows"] == 2)
        self.assertTrue(all(table["rows"] > 0 for table in report["tables"].values()))
        self.assertTrue(report["sessions_revoked"])
        self.assertTrue(report["search_rebuild_required"])
        self.assertTrue(report["files_migration_required"])

        import psycopg

        from app.services.agent_run_store import PostgresAgentRunStore
        from app.services.assurance_record_store import PostgresAssuranceRecordStore
        from app.services.auth_store import PostgresIdentityStore
        from app.services.document_job_store import PostgresDocumentJobStore
        from app.services.document_registry_store import PostgresDocumentRegistry
        from app.services.messaging_store import PostgresMessagingStore
        from app.services.risk_report_store import PostgresRiskReportStore

        self.assertEqual(PostgresIdentityStore(POSTGRES_URL).list_users(), expected_users)
        documents = PostgresDocumentRegistry(POSTGRES_URL).load_registry()
        self.assertEqual(
            [(item["original_filename"], item["version"], item["status"]) for item in documents],
            [("policy.txt", 1, "indexed")],
        )
        conversation = PostgresMessagingStore(POSTGRES_URL).load_conversation("session-1", "alice")
        self.assertEqual([item["content"] for item in conversation], ["Question", "Answer"])
        feedback = PostgresMessagingStore(POSTGRES_URL).list_answer_feedback("alice")
        self.assertEqual([(item["query"], item["helpful"], item["comment"]) for item in feedback],
                         [("Question", True, "useful")])
        assurance = PostgresAssuranceRecordStore(POSTGRES_URL).list_records(
            "exception", {"username": "reviewer", "role": "reviewer"},
        )
        self.assertEqual([item["data"] for item in assurance], [{"scope": "vendor"}])
        agent_runs = PostgresAgentRunStore(POSTGRES_URL).list_runs(
            {"username": "reviewer", "role": "reviewer"},
        )
        self.assertEqual([item["goal"] for item in agent_runs], ["Check the claim"])
        risks = PostgresRiskReportStore(POSTGRES_URL).list("alice")
        self.assertEqual([item["risk_level"] for item in risks], ["high"])
        jobs = PostgresDocumentJobStore(POSTGRES_URL).list_jobs("admin", admin=True)
        self.assertEqual([(item["owner"], item["kind"], item["status"]) for item in jobs],
                         [("alice", "upload", "queued")])
        with psycopg.connect(POSTGRES_URL) as connection:
            controls = connection.execute(
                "SELECT control_name, status, source FROM control_reviews"
            ).fetchall()
            obligations = connection.execute(
                "SELECT owner, status, obligation_count FROM obligation_reports"
            ).fetchall()
            audit = [
                row[0] for row in connection.execute(
                    "SELECT action FROM audit_events ORDER BY sequence"
                ).fetchall()
            ]
        self.assertEqual(controls, [("Access review", "pending_review", {"file": "policy.txt"})])
        self.assertEqual(obligations, [("alice", "pending_review", 2)])
        self.assertEqual(audit, self._source_audit_actions())

    def test_second_run_is_idempotent(self):
        first = migrate_relational_state(
            postgres_url=POSTGRES_URL,
            source_database=workspace_store.DATABASE_PATH,
            users_file=self.users_file,
        )
        second = migrate_relational_state(
            postgres_url=POSTGRES_URL,
            source_database=workspace_store.DATABASE_PATH,
            users_file=self.users_file,
        )
        self.assertEqual(first["tables"], second["tables"])


if __name__ == "__main__":
    unittest.main()
