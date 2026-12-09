"""Contract tests for control-monitoring persistence and API wiring."""

import os
import unittest
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from app.api.control_monitoring import (
    MonitorRequest,
    RemediationRequest,
    create,
    list_alerts,
    list_monitors,
    open_remediation,
)
from app.core import workspace_store
from app.services import audit_trail
from app.services.control_monitoring_store import (
    PostgresControlMonitoringStore,
    SQLiteControlMonitoringStore,
)
from app.services.core_review_store import ReviewConflictError
from app.services.evidence_investigation_store import PostgresEvidenceInvestigationStore


POSTGRES_URL = os.environ.get("COMPLIANCE_TEST_POSTGRES_URL", "")
SCHEMA_PATH = Path(__file__).resolve().parents[2] / "deploy" / "scaling" / "postgres" / "core.sql"
ANALYSIS = {"finding": "supported", "evidence": [], "sources": []}


class ControlStoreContract:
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

    def test_monitor_remediation_and_audit(self):
        monitor = self.store.create_monitor("Access review", "inv-1", None, 30, "alice")
        self.assertEqual(monitor["control_name"], "Access review")
        with self.assertRaises(ReviewConflictError):
            self.store.create_monitor("Other", "inv-1", None, 30, "alice")
        action = self.store.open_remediation(
            monitor["id"], "Repair the process", date.today() + timedelta(days=7), "alice",
        )
        self.assertIsNone(action["closed_at"])
        with self.assertRaises(ReviewConflictError):
            self.store.open_remediation(
                monitor["id"], "Second plan", date.today() + timedelta(days=7), "alice",
            )
        verified = self.store.verify_remediation(
            monitor["id"], action["id"], "inv-2", "Verified.", "reviewer",
        )
        self.assertEqual(verified["verification_id"], "inv-2")
        self.assertEqual(self.store.active_baseline_id(monitor["id"]), "inv-2")
        self.assertEqual(
            self.audit_actions(),
            ["monitor.created", "remediation.opened", "remediation.verified"],
        )

    def test_scan_alerts_open_and_resolve(self):
        monitor = self.store.create_monitor("Access review", "inv-1", None, 30, "alice")
        now = datetime.now(timezone.utc)
        lease = "lease-1"
        self.assertTrue(self.store.claim_scan(lease, now + timedelta(minutes=10), now))
        self.assertFalse(self.store.claim_scan("lease-2", now + timedelta(minutes=10), now))
        self.assertTrue(self.store.complete_scan(
            lease, now - timedelta(seconds=1),
            {(monitor["id"], "doc-1", "missing")},
        ))
        alerts = self.store.list_alerts()
        self.assertEqual(len(alerts["alerts"]), 1)
        self.assertEqual(alerts["alerts"][0]["kind"], "missing")
        self.assertTrue(self.store.claim_scan("lease-2", now + timedelta(minutes=10), now))
        self.assertTrue(self.store.complete_scan(
            "lease-2", now - timedelta(seconds=1), set(),
        ))
        self.assertEqual(self.store.list_alerts()["alerts"], [])


class SQLiteControlStoreTests(ControlStoreContract, unittest.TestCase):
    def make_store(self):
        self.directory = Path(self.enterContext(TemporaryDirectory()))
        self.enterContext(
            patch.object(workspace_store, "DATABASE_PATH", self.directory / "state.sqlite3")
        )
        self.enterContext(patch.object(audit_trail, "AUDIT_FILE", self.directory / "audit.json"))
        workspace_store.initialize_database()
        return SQLiteControlMonitoringStore()

    def reset(self):
        with workspace_store.transaction() as db:
            self.store._ensure(db)
            audit_trail.prepare_audit(db)
            db.execute("DELETE FROM control_monitors")
            db.execute("DELETE FROM control_remediations")
            db.execute("DELETE FROM monitor_alerts")
            db.execute("UPDATE monitor_scan SET due='', lease=NULL, lease_until=NULL, failures=0")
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
class PostgresControlStoreTests(ControlStoreContract, unittest.TestCase):
    def make_store(self):
        import psycopg

        with psycopg.connect(POSTGRES_URL) as connection:
            connection.execute(SCHEMA_PATH.read_text(encoding="utf-8"))
        return PostgresControlMonitoringStore(POSTGRES_URL)

    def reset(self):
        import psycopg

        with psycopg.connect(POSTGRES_URL) as connection:
            connection.execute(
                "TRUNCATE control_monitors, control_remediations, monitor_alerts, "
                "monitor_scan, audit_events RESTART IDENTITY"
            )

    def audit_actions(self):
        import psycopg

        with psycopg.connect(POSTGRES_URL) as connection:
            rows = connection.execute(
                "SELECT action FROM audit_events ORDER BY sequence"
            ).fetchall()
        return [row[0] for row in rows]


@unittest.skipUnless(_postgres_available(), "set COMPLIANCE_TEST_POSTGRES_URL and install requirements-scaling")
class ControlApiWiringTests(unittest.TestCase):
    def setUp(self):
        self.directory = Path(self.enterContext(TemporaryDirectory()))
        import psycopg

        with psycopg.connect(POSTGRES_URL) as connection:
            connection.execute(SCHEMA_PATH.read_text(encoding="utf-8"))
            connection.execute(
                "TRUNCATE control_monitors, control_remediations, monitor_alerts, "
                "monitor_scan, evidence_investigations, impact_reports, audit_events RESTART IDENTITY"
            )
        self.reviewer = {"username": "reviewer", "role": "reviewer"}
        self.investigation = PostgresEvidenceInvestigationStore(POSTGRES_URL).create_investigation(
            "alice", "Synthetic claim.", ANALYSIS, ["doc-1"],
        )
        PostgresEvidenceInvestigationStore(POSTGRES_URL).review_investigation(
            self.investigation["id"], "supported", "reviewer", "Verified.",
        )

    def test_switch_routes_monitor_api_and_worker_to_postgres(self):
        with patch("app.services.storage.backend", return_value="postgres"), patch(
            "app.services.storage.postgres_url", return_value=POSTGRES_URL,
        ), patch("app.api.control_monitoring.list_documents", return_value=[]):
            monitor = create(MonitorRequest(
                control_name="Access review",
                investigation_id=self.investigation["id"],
                max_age_days=30,
            ), self.reviewer)
            self.assertEqual(monitor["control_name"], "Access review")
            listed = list_monitors(self.reviewer, offset=0, horizon_days=30)
            self.assertEqual([item["id"] for item in listed["monitors"]], [monitor["id"]])
            action = open_remediation(monitor["id"], RemediationRequest(
                plan="Repair the process", due_on=date.today() + timedelta(days=7),
            ), self.reviewer)
            self.assertEqual(action["monitor_id"], monitor["id"])
            self.assertEqual(list_alerts(self.reviewer)["alerts"], [])
        import psycopg

        with psycopg.connect(POSTGRES_URL) as connection:
            self.assertEqual(
                connection.execute("SELECT COUNT(*) FROM control_monitors").fetchone()[0], 1,
            )
            self.assertEqual(
                connection.execute("SELECT COUNT(*) FROM control_remediations").fetchone()[0], 1,
            )


if __name__ == "__main__":
    unittest.main()
