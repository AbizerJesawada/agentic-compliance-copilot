"""Postgres wiring for the exception API."""

import os
import unittest
from pathlib import Path
from unittest.mock import patch

from app.api.exceptions import get_exception, list_exceptions
from app.services.assurance_record_store import PostgresAssuranceRecordStore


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
class ExceptionApiWiringTests(unittest.TestCase):
    def test_exception_reads_use_postgres(self):
        import psycopg

        with psycopg.connect(POSTGRES_URL) as connection:
            connection.execute(SCHEMA_PATH.read_text(encoding="utf-8"))
            connection.execute("TRUNCATE assurance_records, assurance_events, audit_events RESTART IDENTITY")
        record = PostgresAssuranceRecordStore(POSTGRES_URL).create_record(
            "exception", "alice", {
                "status": "pending_review", "valid_from": "2026-01-01",
                "expires_on": "2026-12-31", "control_key": "access",
            }, "exception.proposed",
        )
        user = {"username": "alice", "role": "analyst"}
        with patch("app.services.storage.backend", return_value="postgres"), patch(
            "app.services.storage.postgres_url", return_value=POSTGRES_URL,
        ):
            self.assertEqual(
                [item["id"] for item in list_exceptions(user, limit=50, offset=0)["records"]], [record["id"]],
            )
            self.assertEqual(get_exception(record["id"], user)["id"], record["id"])


if __name__ == "__main__":
    unittest.main()
