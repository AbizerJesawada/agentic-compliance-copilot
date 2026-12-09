"""Contract tests for agent-run persistence."""

import os
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from app.core import workspace_store
from app.services import audit_trail
from app.services.agent_run_store import PostgresAgentRunStore, SQLiteAgentRunStore
from app.services.core_review_store import ReviewConflictError, ReviewNotFoundError


POSTGRES_URL = os.environ.get("COMPLIANCE_TEST_POSTGRES_URL", "")
SCHEMA_PATH = Path(__file__).resolve().parents[2] / "deploy" / "scaling" / "postgres" / "core.sql"
RESULT = {
    "verdict": "supports",
    "sufficiency": {"score": 0.8},
    "requires_review": False,
    "steps": 3,
    "termination": "sufficient",
    "elapsed_ms": 12.5,
    "trace": [],
}


class AgentRunStoreContract:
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
        self.run = self.store.create_run("alice", "Check the claim", RESULT)

    def test_create_list_and_get(self):
        self.assertEqual(self.run["verdict"], "supports")
        self.assertFalse(self.run["requires_review"])
        self.assertEqual(self.run["result"]["steps"], 3)
        listed = self.store.list_runs({"username": "alice", "role": "analyst"})
        self.assertEqual([item["id"] for item in listed], [self.run["id"]])
        fetched = self.store.get_run(self.run["id"], {"username": "alice", "role": "analyst"})
        self.assertEqual(fetched["result"]["verdict"], "supports")

    def test_owner_and_reviewer_visibility(self):
        with self.assertRaises(ReviewNotFoundError):
            self.store.get_run(self.run["id"], {"username": "bob", "role": "analyst"})
        self.assertEqual(
            self.store.get_run(self.run["id"], {"username": "reviewer", "role": "reviewer"})["id"],
            self.run["id"],
        )
        self.assertEqual(self.store.list_runs({"username": "bob", "role": "analyst"}), [])

    def test_review_writes_audit_and_conflicts(self):
        reviewed = self.store.review_run(self.run["id"], "accepted", "reviewer", "Reviewed")
        self.assertEqual(reviewed["status"], "accepted")
        self.assertEqual(reviewed["reviewer"], "reviewer")
        with self.assertRaises(ReviewConflictError):
            self.store.review_run(self.run["id"], "changes_requested", "reviewer", "Again")
        self.assertEqual(self.audit_actions(), ["agent.investigated", "agent.reviewed"])

    def test_missing_run(self):
        with self.assertRaises(ReviewNotFoundError):
            self.store.get_run("missing", {"username": "alice", "role": "analyst"})


class SQLiteAgentRunStoreTests(AgentRunStoreContract, unittest.TestCase):
    def make_store(self):
        self.directory = Path(self.enterContext(TemporaryDirectory()))
        self.enterContext(
            patch.object(workspace_store, "DATABASE_PATH", self.directory / "state.sqlite3")
        )
        self.enterContext(patch.object(audit_trail, "AUDIT_FILE", self.directory / "audit.json"))
        workspace_store.initialize_database()
        return SQLiteAgentRunStore()

    def reset(self):
        with workspace_store.transaction() as db:
            audit_trail.prepare_audit(db)
            db.execute("DELETE FROM agent_runs")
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
class PostgresAgentRunStoreTests(AgentRunStoreContract, unittest.TestCase):
    def make_store(self):
        import psycopg

        with psycopg.connect(POSTGRES_URL) as connection:
            connection.execute(SCHEMA_PATH.read_text(encoding="utf-8"))
        return PostgresAgentRunStore(POSTGRES_URL)

    def reset(self):
        import psycopg

        with psycopg.connect(POSTGRES_URL) as connection:
            connection.execute("TRUNCATE agent_runs, audit_events RESTART IDENTITY")

    def audit_actions(self):
        import psycopg

        with psycopg.connect(POSTGRES_URL) as connection:
            rows = connection.execute("SELECT action FROM audit_events ORDER BY sequence").fetchall()
        return [row[0] for row in rows]


if __name__ == "__main__":
    unittest.main()
