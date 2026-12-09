"""Cutover parity: the same identity and registry scenarios on both backends."""

import os
import time
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from app.core import workspace_store
from app.services import (
    assurance_store,
    audit_trail,
    control_review,
    conversation_memory,
    document_registry,
    user_feedback,
)
from app.services.assurance_record_store import (
    AssuranceConflictError,
    AssuranceNotFoundError,
    PostgresAssuranceRecordStore,
    SQLiteAssuranceRecordStore,
)
from app.services.auth_store import PostgresIdentityStore, SQLiteIdentityStore
from app.services.core_review_store import PostgresReviewStore, SQLiteReviewStore
from app.services.document_registry_store import (
    PostgresDocumentRegistry,
    SQLiteDocumentRegistry,
)
from app.services.messaging_store import PostgresMessagingStore, SQLiteMessagingStore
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


def messaging_scenario(store) -> dict:
    store.save_conversation_turn("session-1", "First question", "First answer", "alice")
    store.save_conversation_turn("session-1", "Second question", "Second answer", "alice")
    store.save_conversation_turn("session-2", "Other question", "Other answer", "alice")
    store.save_conversation_turn("session-1", "Bob question", "Bob answer", "bob")

    def messages(owner, session_id):
        return [
            (message["role"], message["content"])
            for message in store.load_conversation(session_id, owner)
        ]

    sessions = sorted(
        (
            session["session_id"], session["title"], session["message_count"],
            session["last_message"],
        )
        for session in store.list_conversation_sessions("alice")
    )

    store.save_answer_feedback("session-1", "q1", True, "alice", "useful")
    store.save_answer_feedback("session-1", "q2", False, "alice", None)
    store.save_answer_feedback(None, "legacy question", True, "legacy", None)

    def feedback(owner, **kwargs):
        return sorted(
            (item["query"], item["helpful"], item["comment"])
            for item in store.list_answer_feedback(owner, **kwargs)
        )

    return {
        "alice": messages("alice", "session-1"),
        "bob": messages("bob", "session-1"),
        "session_two": messages("alice", "session-2"),
        "unknown": messages("alice", "missing-session"),
        "sessions": sessions,
        "feedback": feedback("alice"),
        "helpful": feedback("alice", helpful=True),
        "legacy_hidden": feedback("alice"),
        "legacy_included": feedback("alice", include_legacy=True),
    }


def assurance_scenario(store, *, audit_actions, event_count) -> dict:
    record = store.create_record(
        "exception", "alice", {"scope": "vendor"}, "exception.created",
    )
    created = (record["kind"], record["owner"], record["revision"], record["data"])
    owner_view = store.get_record(
        record["id"], "exception", {"username": "alice", "role": "analyst"},
    )
    try:
        store.get_record(record["id"], "exception", {"username": "bob", "role": "analyst"})
        hidden_from_analyst = False
    except AssuranceNotFoundError:
        hidden_from_analyst = True
    reviewer_view = store.get_record(
        record["id"], "exception", {"username": "reviewer", "role": "reviewer"},
    )
    revised = store.revise_record(
        record["id"], "exception", {"username": "alice", "role": "analyst"},
        {"scope": "vendor", "approved": True}, "exception.approved",
        expected_revision=1,
    )
    try:
        store.revise_record(
            record["id"], "exception", {"username": "alice", "role": "analyst"},
            {"scope": "other"}, "exception.changed", expected_revision=1,
        )
        stale_conflict = False
    except AssuranceConflictError:
        stale_conflict = True
    return {
        "created": created,
        "owner_view": owner_view["data"],
        "reviewer_view": reviewer_view["id"] == record["id"],
        "hidden_from_analyst": hidden_from_analyst,
        "owner_list": len(store.list_records(
            "exception", {"username": "alice", "role": "analyst"},
        )),
        "analyst_list": len(store.list_records(
            "exception", {"username": "bob", "role": "analyst"},
        )),
        "reviewer_list": len(store.list_records(
            "exception", {"username": "reviewer", "role": "reviewer"},
        )),
        "revised": (revised["revision"], revised["data"]),
        "stale_conflict": stale_conflict,
        "events": event_count(),
        "audit": audit_actions(),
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
            conversation_memory._ensure(db)
            user_feedback._ensure(db)
            assurance_store.prepare(db)
            audit_trail.prepare_audit(db)
            db.execute("DELETE FROM control_reviews")
            db.execute("DELETE FROM obligation_reports")
            db.execute("DELETE FROM conversation_messages")
            db.execute("DELETE FROM answer_feedback")
            db.execute("DELETE FROM assurance_records")
            db.execute("DELETE FROM assurance_events")
            db.execute("DELETE FROM audit_events")
        with psycopg.connect(POSTGRES_URL) as connection:
            connection.execute(SCHEMA_PATH.read_text(encoding="utf-8"))
        PostgresIdentityStore(POSTGRES_URL).list_users()
        with psycopg.connect(POSTGRES_URL) as connection:
            connection.execute(
                "TRUNCATE documents, users, auth_sessions, audit_events, "
                "control_reviews, obligation_reports, conversation_messages, "
                "answer_feedback, assurance_records, assurance_events RESTART IDENTITY"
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

    def test_messaging_parity(self):
        sqlite = messaging_scenario(SQLiteMessagingStore())
        postgres = messaging_scenario(PostgresMessagingStore(POSTGRES_URL))
        self.assertEqual(sqlite, postgres)

    def test_assurance_parity(self):
        import psycopg

        def sqlite_audit_actions():
            return [entry["action"] for entry in reversed(audit_trail.list_audit_entries(100))]

        def sqlite_event_count():
            with workspace_store.transaction() as db:
                assurance_store.prepare(db)
                return db.execute("SELECT COUNT(*) FROM assurance_events").fetchone()[0]

        def postgres_audit_actions():
            with psycopg.connect(POSTGRES_URL) as connection:
                rows = connection.execute(
                    "SELECT action FROM audit_events ORDER BY sequence"
                ).fetchall()
            return [row[0] for row in rows]

        def postgres_event_count():
            with psycopg.connect(POSTGRES_URL) as connection:
                return connection.execute(
                    "SELECT COUNT(*) FROM assurance_events"
                ).fetchone()[0]

        sqlite = assurance_scenario(
            SQLiteAssuranceRecordStore(),
            audit_actions=sqlite_audit_actions,
            event_count=sqlite_event_count,
        )
        postgres = assurance_scenario(
            PostgresAssuranceRecordStore(POSTGRES_URL),
            audit_actions=postgres_audit_actions,
            event_count=postgres_event_count,
        )
        self.assertEqual(sqlite, postgres)


if __name__ == "__main__":
    unittest.main()
