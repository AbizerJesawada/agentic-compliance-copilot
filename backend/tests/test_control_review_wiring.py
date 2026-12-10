"""Postgres wiring for control-review service functions."""

import os
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from app.services import control_review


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


@unittest.skipUnless(_postgres_available(), "set COMPLIANCE_TEST_POSTGRES_URL and install requirements-scaling")
class ControlReviewWiringTests(unittest.TestCase):
    def setUp(self):
        import psycopg

        with psycopg.connect(POSTGRES_URL) as connection:
            connection.execute(SCHEMA_PATH.read_text(encoding="utf-8"))
            connection.execute("TRUNCATE control_reviews, audit_events RESTART IDENTITY")
        self.settings = SimpleNamespace(
            storage_backend="postgres", postgres_url=POSTGRES_URL,
        )

    def test_control_review_functions_use_postgres(self):
        with patch.object(control_review, "settings", self.settings):
            added = control_review.save_pending_controls([{
                "control_name": "Access review",
                "evidence": "Quarterly review",
                "recommendation": "Review access",
                "source": {"file": "policy.txt"},
            }], "seed query")
            self.assertEqual(len(added), 1)
            self.assertEqual(
                [item["control_name"] for item in control_review.list_controls()],
                ["Access review"],
            )
            reviewed = control_review.review_control(
                added[0]["id"], "approved", "reviewer", "Reviewed",
            )
            self.assertEqual(reviewed["status"], "approved")
            self.assertEqual(reviewed["reviewer"], "reviewer")
        import psycopg

        with psycopg.connect(POSTGRES_URL) as connection:
            self.assertEqual(
                connection.execute("SELECT COUNT(*) FROM control_reviews").fetchone()[0], 1,
            )
            actions = [
                row[0] for row in connection.execute(
                    "SELECT action FROM audit_events ORDER BY sequence"
                ).fetchall()
            ]
        self.assertEqual(actions, ["control.approved"])


if __name__ == "__main__":
    unittest.main()
