"""Atomic decision-plus-audit contract for the Postgres core schema.

This is a schema-level proof, not a wired application adapter. It runs only
when COMPLIANCE_TEST_POSTGRES_URL points at a reachable Postgres with the test
schema available.
"""

import json
import os
import unittest
from pathlib import Path


POSTGRES_URL = os.environ.get("COMPLIANCE_TEST_POSTGRES_URL", "")
SCHEMA_PATH = Path(__file__).resolve().parents[2] / "deploy" / "scaling" / "postgres" / "core.sql"


def _available() -> bool:
    if not POSTGRES_URL:
        return False
    try:
        import psycopg

        with psycopg.connect(POSTGRES_URL) as connection:
            connection.execute("SELECT 1")
    except Exception:
        return False
    return True


@unittest.skipUnless(_available(), "set COMPLIANCE_TEST_POSTGRES_URL and install requirements-scaling")
class PostgresCoreContractTests(unittest.TestCase):
    def setUp(self):
        import psycopg

        schema = SCHEMA_PATH.read_text(encoding="utf-8")
        with psycopg.connect(POSTGRES_URL) as connection:
            connection.execute(schema)
        self.reset()

    def reset(self):
        import psycopg

        with psycopg.connect(POSTGRES_URL) as connection:
            connection.execute(
                "TRUNCATE audit_events, control_reviews, obligation_reports, "
                "agent_runs RESTART IDENTITY"
            )

    def _count(self, table: str) -> int:
        import psycopg

        with psycopg.connect(POSTGRES_URL) as connection:
            return connection.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]

    def _control(self, connection):
        connection.execute(
            "INSERT INTO control_reviews "
            "(id, control_name, evidence, status, created_at, source) "
            "VALUES ('control-1', 'Access review', 'Quarterly review', "
            "'pending_review', now(), %s::jsonb)",
            (json.dumps({"document_id": "doc-1"}),),
        )

    def _audit(self, connection, action: str = "control.approved"):
        connection.execute(
            "INSERT INTO audit_events (id, \"timestamp\", action, username, details) "
            "VALUES ('audit-1', now(), %s, 'reviewer', %s::jsonb)",
            (action, json.dumps({"control_id": "control-1"})),
        )

    def test_decision_and_audit_commit_together(self):
        import psycopg

        with psycopg.connect(POSTGRES_URL) as connection:
            self._control(connection)
            self._audit(connection)
        self.assertEqual(self._count("control_reviews"), 1)
        self.assertEqual(self._count("audit_events"), 1)

    def test_exception_rolls_back_both_rows(self):
        import psycopg

        with self.assertRaises(RuntimeError):
            with psycopg.connect(POSTGRES_URL) as connection:
                self._control(connection)
                self._audit(connection)
                raise RuntimeError("forced rollback")
        self.assertEqual(self._count("control_reviews"), 0)
        self.assertEqual(self._count("audit_events"), 0)

    def test_invalid_decision_rejects_the_transaction(self):
        import psycopg

        with self.assertRaises(psycopg.errors.CheckViolation):
            with psycopg.connect(POSTGRES_URL) as connection:
                connection.execute(
                    "INSERT INTO control_reviews "
                    "(id, control_name, evidence, status, created_at) "
                    "VALUES ('bad', 'x', 'y', 'not-a-status', now())"
                )
                self._audit(connection, "control.rejected")
        self.assertEqual(self._count("control_reviews"), 0)
        self.assertEqual(self._count("audit_events"), 0)

    def test_obligation_decision_and_audit_commit_together(self):
        import psycopg

        with psycopg.connect(POSTGRES_URL) as connection:
            connection.execute(
                "INSERT INTO obligation_reports "
                "(id, owner, created_at, status, document_count, obligation_count, "
                "conflict_count, high_priority_test_count, data) "
                "VALUES ('report-1', 'reviewer', now(), 'pending_review', 2, 5, 1, 2, "
                "%s::jsonb)",
                (json.dumps({"obligations": []}),),
            )
            self._audit(connection, "obligations.reviewed")
        self.assertEqual(self._count("obligation_reports"), 1)
        self.assertEqual(self._count("audit_events"), 1)


if __name__ == "__main__":
    unittest.main()
