"""Postgres wiring for live-evidence and vendor-promise reads."""

import os
import unittest
from pathlib import Path
from unittest.mock import patch

from app.api.live_evidence import run, runs
from app.api.vendor_promises import get_promise, list_promises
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
class AssuranceApiWiringTests(unittest.TestCase):
    def setUp(self):
        import psycopg

        with psycopg.connect(POSTGRES_URL) as connection:
            connection.execute(SCHEMA_PATH.read_text(encoding="utf-8"))
            connection.execute("TRUNCATE assurance_records, assurance_events, audit_events RESTART IDENTITY")
        self.store = PostgresAssuranceRecordStore(POSTGRES_URL)
        self.user = {"username": "alice", "role": "analyst"}
        self.live = self.store.create_record(
            "live_run", "alice", {"status": "ok"}, "live_evidence.collected",
        )
        self.promise = self.store.create_record(
            "vendor_promise", "alice", {"status": "pending_review"}, "vendor_promise.proposed",
        )

    def test_live_and_vendor_reads_use_postgres(self):
        with patch("app.services.storage.backend", return_value="postgres"), patch(
            "app.services.storage.postgres_url", return_value=POSTGRES_URL,
        ):
            self.assertEqual(
                [item["id"] for item in runs(self.user, limit=50, offset=0)["records"]],
                [self.live["id"]],
            )
            self.assertEqual(run(self.live["id"], self.user)["id"], self.live["id"])
            self.assertEqual(
                [item["id"] for item in list_promises(self.user)["records"]],
                [self.promise["id"]],
            )
            self.assertEqual(
                get_promise(self.promise["id"], self.user)["id"], self.promise["id"],
            )


    def test_historical_events_use_postgres(self):
        from datetime import datetime, timedelta, timezone

        rows = self.store.historical_records(
            self.user, datetime.now(timezone.utc) + timedelta(minutes=1),
        )
        self.assertEqual([row["kind"] for row in rows], ["live_run"])


if __name__ == "__main__":
    unittest.main()
