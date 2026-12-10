"""Postgres wiring for the agent-run API."""

import os
import unittest
from pathlib import Path
from unittest.mock import patch

from app.api.agent import InvestigateRequest, ReviewRequest, investigate, list_runs, review_run


POSTGRES_URL = os.environ.get("COMPLIANCE_TEST_POSTGRES_URL", "")
SCHEMA_PATH = Path(__file__).resolve().parents[2] / "deploy" / "scaling" / "postgres" / "core.sql"
RESULT = {
    "verdict": "supports",
    "sufficiency": {"score": 0.8},
    "requires_review": True,
    "steps": 3,
    "termination": "sufficient",
    "elapsed_ms": 12.5,
    "trace": [],
}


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
class AgentRunWiringTests(unittest.TestCase):
    def setUp(self):
        import psycopg

        with psycopg.connect(POSTGRES_URL) as connection:
            connection.execute(SCHEMA_PATH.read_text(encoding="utf-8"))
            connection.execute("TRUNCATE agent_runs, audit_events RESTART IDENTITY")

    def test_agent_api_uses_postgres(self):
        class FakeAgent:
            def run(self, goal, top_k=6, max_steps=8):
                return dict(RESULT)

        with patch("app.api.agent.EvidenceAgent", FakeAgent), patch(
            "app.services.storage.backend", return_value="postgres",
        ), patch(
            "app.services.storage.postgres_url", return_value=POSTGRES_URL,
        ):
            run = investigate(
                InvestigateRequest(goal="Check the claim"),
                {"username": "alice", "role": "analyst"},
            )
            self.assertEqual(run["verdict"], "supports")
            self.assertEqual(
                [item["id"] for item in list_runs(
                    {"username": "alice", "role": "analyst"},
                )["runs"]],
                [run["id"]],
            )
            reviewed = review_run(
                run["id"],
                ReviewRequest(decision="accepted", note="Reviewed."),
                {"username": "reviewer", "role": "reviewer"},
            )
        self.assertEqual(reviewed["status"], "accepted")
        import psycopg

        with psycopg.connect(POSTGRES_URL) as connection:
            self.assertEqual(
                connection.execute("SELECT COUNT(*) FROM agent_runs").fetchone()[0], 1,
            )
            actions = [
                row[0] for row in connection.execute(
                    "SELECT action FROM audit_events ORDER BY sequence"
                ).fetchall()
            ]
        self.assertEqual(actions, ["agent.investigated", "agent.reviewed"])


if __name__ == "__main__":
    unittest.main()
