"""Contract tests for risk-report persistence."""

import os
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import patch

from app.core import workspace_store
from app.services import risk_reports
from app.services.risk_report_store import PostgresRiskReportStore, SQLiteRiskReportStore


POSTGRES_URL = os.environ.get("COMPLIANCE_TEST_POSTGRES_URL", "")
SCHEMA_PATH = Path(__file__).resolve().parents[2] / "deploy" / "scaling" / "postgres" / "core.sql"
RESULT = {
    "risk_level": "high",
    "risk_score": 0.8,
    "risk_summary": "Synthetic risk",
    "signals": [{"rule": "test"}],
}


class RiskReportStoreContract:
    store = None

    def make_store(self):
        raise NotImplementedError

    def reset(self):
        raise NotImplementedError

    def setUp(self):
        self.store = self.make_store()
        self.reset()

    def test_save_and_list(self):
        saved = self.store.save(RESULT, "alice")
        self.assertEqual(saved["owner"], "alice")
        self.assertEqual(saved["risk_level"], "high")
        listed = self.store.list("alice")
        self.assertEqual([item["id"] for item in listed], [saved["id"]])
        self.assertEqual(listed[0]["signals"][0]["rule"], "test")

    def test_owner_scoping(self):
        self.store.save(RESULT, "alice")
        self.assertEqual(self.store.list("bob"), [])


class SQLiteRiskReportStoreTests(RiskReportStoreContract, unittest.TestCase):
    def make_store(self):
        self.directory = Path(self.enterContext(TemporaryDirectory()))
        self.enterContext(
            patch.object(workspace_store, "DATABASE_PATH", self.directory / "state.sqlite3")
        )
        workspace_store.initialize_database()
        return SQLiteRiskReportStore()

    def reset(self):
        with workspace_store.transaction() as db:
            workspace_store.save_state(db, "risk_reports", [])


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
class PostgresRiskReportStoreTests(RiskReportStoreContract, unittest.TestCase):
    def make_store(self):
        import psycopg

        with psycopg.connect(POSTGRES_URL) as connection:
            connection.execute(SCHEMA_PATH.read_text(encoding="utf-8"))
        return PostgresRiskReportStore(POSTGRES_URL)

    def reset(self):
        import psycopg

        with psycopg.connect(POSTGRES_URL) as connection:
            connection.execute("TRUNCATE risk_reports")


@unittest.skipUnless(_postgres_available(), "set COMPLIANCE_TEST_POSTGRES_URL and install requirements-scaling")
class RiskApiWiringTests(unittest.TestCase):
    def setUp(self):
        import psycopg

        with psycopg.connect(POSTGRES_URL) as connection:
            connection.execute(SCHEMA_PATH.read_text(encoding="utf-8"))
            connection.execute("TRUNCATE risk_reports")

    def test_risk_service_functions_use_postgres(self):
        settings = SimpleNamespace(
            storage_backend="postgres", postgres_url=POSTGRES_URL,
        )
        with patch.object(risk_reports, "settings", settings):
            risk_reports.save_risk_report(RESULT, "alice")
            reports = risk_reports.load_analyzed_risks("alice")
        self.assertEqual([item["risk_level"] for item in reports], ["high"])
        self.assertEqual(risk_reports.load_analyzed_risks("bob"), [])
        import psycopg

        with psycopg.connect(POSTGRES_URL) as connection:
            self.assertEqual(
                connection.execute("SELECT COUNT(*) FROM risk_reports").fetchone()[0], 1,
            )


if __name__ == "__main__":
    unittest.main()
