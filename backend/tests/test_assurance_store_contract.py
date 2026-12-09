"""Contract tests for the assurance record/event store adapters."""

import os
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from app.core import workspace_store
from app.services import assurance_store, audit_trail
from app.services.assurance_record_store import (
    AssuranceConflictError,
    AssuranceNotFoundError,
    PostgresAssuranceRecordStore,
    SQLiteAssuranceRecordStore,
)


POSTGRES_URL = os.environ.get("COMPLIANCE_TEST_POSTGRES_URL", "")
SCHEMA_PATH = Path(__file__).resolve().parents[2] / "deploy" / "scaling" / "postgres" / "core.sql"


class AssuranceRecordStoreContract:
    store = None

    def make_store(self):
        raise NotImplementedError

    def reset(self):
        raise NotImplementedError

    def audit_actions(self) -> list[str]:
        raise NotImplementedError

    def event_count(self) -> int:
        raise NotImplementedError

    def setUp(self):
        self.store = self.make_store()
        self.reset()

    def test_create_and_get(self):
        record = self.store.create_record("exception", "alice", {"scope": "vendor"}, "exception.created")
        self.assertEqual(record["kind"], "exception")
        self.assertEqual(record["owner"], "alice")
        self.assertEqual(record["revision"], 1)
        fetched = self.store.get_record(record["id"], "exception", {"username": "alice", "role": "analyst"})
        self.assertEqual(fetched["data"], {"scope": "vendor"})

    def test_owner_and_reviewer_visibility(self):
        record = self.store.create_record("exception", "alice", {"scope": "vendor"}, "exception.created")
        with self.assertRaises(AssuranceNotFoundError):
            self.store.get_record(record["id"], "exception", {"username": "bob", "role": "analyst"})
        self.assertEqual(
            self.store.get_record(record["id"], "exception", {"username": "reviewer", "role": "reviewer"})["id"],
            record["id"],
        )
        self.assertEqual(self.store.list_records("exception", {"username": "bob", "role": "analyst"}), [])
        self.assertEqual(len(self.store.list_records("exception", {"username": "reviewer", "role": "reviewer"})), 1)

    def test_revise_and_conflict(self):
        record = self.store.create_record("exception", "alice", {"scope": "vendor"}, "exception.created")
        revised = self.store.revise_record(
            record["id"], "exception", {"username": "alice", "role": "analyst"},
            {"scope": "vendor", "approved": True}, "exception.approved", expected_revision=1,
        )
        self.assertEqual(revised["revision"], 2)
        self.assertEqual(revised["data"]["approved"], True)
        with self.assertRaises(AssuranceConflictError):
            self.store.revise_record(
                record["id"], "exception", {"username": "alice", "role": "analyst"},
                {"scope": "other"}, "exception.changed", expected_revision=1,
            )

    def test_missing_record(self):
        with self.assertRaises(AssuranceNotFoundError):
            self.store.get_record("missing", "exception", {"username": "alice", "role": "analyst"})

    def test_events_and_audit(self):
        record = self.store.create_record("exception", "alice", {"scope": "vendor"}, "exception.created")
        self.store.revise_record(
            record["id"], "exception", {"username": "alice", "role": "analyst"},
            {"scope": "vendor", "approved": True}, "exception.approved", expected_revision=1,
        )
        self.assertEqual(self.event_count(), 2)
        self.assertEqual(self.audit_actions(), ["exception.created", "exception.approved"])


class SQLiteAssuranceRecordStoreTests(AssuranceRecordStoreContract, unittest.TestCase):
    def make_store(self):
        self.directory = Path(self.enterContext(TemporaryDirectory()))
        self.enterContext(
            patch.object(workspace_store, "DATABASE_PATH", self.directory / "state.sqlite3")
        )
        self.enterContext(patch.object(audit_trail, "AUDIT_FILE", self.directory / "audit.json"))
        workspace_store.initialize_database()
        return SQLiteAssuranceRecordStore()

    def reset(self):
        with workspace_store.transaction() as db:
            assurance_store.prepare(db)
            audit_trail.prepare_audit(db)
            db.execute("DELETE FROM assurance_events")
            db.execute("DELETE FROM assurance_records")
            db.execute("DELETE FROM audit_events")

    def audit_actions(self):
        return [entry["action"] for entry in reversed(audit_trail.list_audit_entries(100))]

    def event_count(self):
        with workspace_store.transaction() as db:
            assurance_store.prepare(db)
            return db.execute("SELECT COUNT(*) FROM assurance_events").fetchone()[0]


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
class PostgresAssuranceRecordStoreTests(AssuranceRecordStoreContract, unittest.TestCase):
    def make_store(self):
        import psycopg

        with psycopg.connect(POSTGRES_URL) as connection:
            connection.execute(SCHEMA_PATH.read_text(encoding="utf-8"))
        return PostgresAssuranceRecordStore(POSTGRES_URL)

    def reset(self):
        import psycopg

        with psycopg.connect(POSTGRES_URL) as connection:
            connection.execute(
                "TRUNCATE assurance_records, assurance_events, audit_events RESTART IDENTITY"
            )

    def audit_actions(self):
        import psycopg

        with psycopg.connect(POSTGRES_URL) as connection:
            rows = connection.execute(
                "SELECT action FROM audit_events ORDER BY sequence"
            ).fetchall()
        return [row[0] for row in rows]

    def event_count(self):
        import psycopg

        with psycopg.connect(POSTGRES_URL) as connection:
            return connection.execute("SELECT COUNT(*) FROM assurance_events").fetchone()[0]


if __name__ == "__main__":
    unittest.main()
