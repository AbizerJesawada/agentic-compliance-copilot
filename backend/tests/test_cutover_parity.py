"""Cutover parity: the same identity and registry scenarios on both backends."""

import os
import time
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from app.core import workspace_store
from app.services import audit_trail, control_review, document_registry
from app.services.auth_store import PostgresIdentityStore, SQLiteIdentityStore
from app.services.core_review_store import PostgresReviewStore, SQLiteReviewStore
from app.services.document_registry_store import (
    PostgresDocumentRegistry,
    SQLiteDocumentRegistry,
)
from app.services.obligation_report_store import (
    PostgresObligationReportStore,
    SQLiteObligationReportStore,
)


POSTGRES_URL = os.environ.get("COMPLIANCE_TEST_POSTGRES_URL", "")
SCHEMA_PATH = Path(__file__).resolve().parents[2] / "deploy" / "scaling" / "postgres" / "core.sql"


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


def identity_scenario(store) -> dict:
    store.save_users([])
    store.save_users([
        {"username": "bob", "role": "reviewer", "password_hash": "b"},
        {"username": "alice", "role": "analyst", "password_hash": "a"},
    ])
    now = time.time()
    store.create_session("hash-1", "alice", "analyst", now + 3600)
    before = store.get_session("hash-1", now)
    store.delete_session("hash-1")
    after = store.get_session("hash-1", now)
    return {
        "users": sorted((user["username"], user["role"]) for user in store.list_users()),
        "before": before,
        "after": after,
    }


def registry_scenario(store) -> dict:
    first = store.register_document(
        "parity-policy.txt", "saved-1.txt",
        Path("/synthetic/saved-1.txt"), Path("/synthetic/saved-1.txt"),
        Path("/synthetic/saved-1.json"), 10, 100, "alice",
    )
    second = store.register_document(
        "parity-policy.txt", "saved-2.txt",
        Path("/synthetic/saved-2.txt"), Path("/synthetic/saved-2.txt"),
        Path("/synthetic/saved-2.json"), 10, 100, "alice",
    )
    before_delete = [
        (item["original_filename"], item["version"], item["status"],
         item["superseded_by"] is not None)
        for item in store.load_registry()
    ]
    current = [item["original_filename"] for item in store.retrieval_documents()]
    history = sorted(
        (item["original_filename"], item["version"])
        for item in store.retrieval_documents(include_history=True)
    )
    store.delete_document(second["id"])
    after_delete = [
        (item["original_filename"], item["version"], item["status"],
         item["superseded_by"] is not None)
        for item in store.load_registry()
    ]
    return {
        "before_delete": before_delete,
        "current": current,
        "history": history,
        "after_delete": after_delete,
        "first_id_stable": store.get_document(first["id"]) is not None,
    }


ANALYSIS = {
    "summary": {
        "document_count": 1,
        "obligation_count": 3,
        "conflict_count": 1,
        "high_priority_test_count": 1,
    },
    "obligations": [],
}


def review_scenario(review_store, report_store, *, seed_control) -> dict:
    control_id = seed_control()
    control = review_store.review_control(control_id, "approved", "reviewer", "Reviewed")
    report = report_store.create_report("alice", ANALYSIS, ["doc-1"])
    reviewed = report_store.review_report(report["id"], "accepted", "reviewer", "Accepted")
    return {
        "control": (control["status"], control["reviewer"], control["review_note"]),
        "obligation": (
            reviewed["status"],
            reviewed["reviewer"],
            reviewed["analysis"]["summary"]["obligation_count"],
        ),
    }


@unittest.skipUnless(_postgres_available(), "set COMPLIANCE_TEST_POSTGRES_URL and install requirements-scaling")
class CutoverParityTests(unittest.TestCase):
    def setUp(self):
        import psycopg

        self.directory = Path(self.enterContext(TemporaryDirectory()))
        self.enterContext(
            patch.object(workspace_store, "DATABASE_PATH", self.directory / "state.sqlite3")
        )
        self.enterContext(
            patch.object(document_registry, "REGISTRY_FILE", self.directory / "documents.json")
        )
        self.enterContext(patch.object(audit_trail, "AUDIT_FILE", self.directory / "audit.json"))
        workspace_store.initialize_database()
        with workspace_store.transaction() as db:
            db.execute("DELETE FROM documents")
            db.execute("DELETE FROM auth_sessions")
            db.execute("DELETE FROM audit_events")
            control_review._ensure(db)
            db.execute(SQLiteObligationReportStore.DDL)
            db.execute("DELETE FROM control_reviews")
            db.execute("DELETE FROM obligation_reports")
        with psycopg.connect(POSTGRES_URL) as connection:
            connection.execute(SCHEMA_PATH.read_text(encoding="utf-8"))
        PostgresIdentityStore(POSTGRES_URL).list_users()
        with psycopg.connect(POSTGRES_URL) as connection:
            connection.execute(
                "TRUNCATE documents, users, auth_sessions, audit_events, "
                "control_reviews, obligation_reports RESTART IDENTITY"
            )

    def test_identity_parity(self):
        sqlite = identity_scenario(SQLiteIdentityStore(self.directory / "users.json"))
        postgres = identity_scenario(PostgresIdentityStore(POSTGRES_URL))
        self.assertEqual(sqlite, postgres)

    def test_registry_parity(self):
        sqlite = registry_scenario(SQLiteDocumentRegistry())
        postgres = registry_scenario(PostgresDocumentRegistry(POSTGRES_URL))
        self.assertEqual(sqlite, postgres)

    def test_review_and_obligation_parity(self):
        import psycopg

        def sqlite_control():
            added = control_review.save_pending_controls([{
                "control_name": "Access review",
                "evidence": "Quarterly review",
                "recommendation": "Review access",
            }], "seed")
            return added[0]["id"]

        def postgres_control():
            with psycopg.connect(POSTGRES_URL) as connection:
                connection.execute(
                    "INSERT INTO control_reviews "
                    "(id, control_name, evidence, recommendation, status, created_at) "
                    "VALUES ('control-1', 'Access review', 'Quarterly review', "
                    "'Review access', 'pending_review', now())"
                )
            return "control-1"

        sqlite = review_scenario(
            SQLiteReviewStore(), SQLiteObligationReportStore(), seed_control=sqlite_control,
        )
        postgres = review_scenario(
            PostgresReviewStore(POSTGRES_URL), PostgresObligationReportStore(POSTGRES_URL),
            seed_control=postgres_control,
        )
        self.assertEqual(sqlite, postgres)


if __name__ == "__main__":
    unittest.main()
