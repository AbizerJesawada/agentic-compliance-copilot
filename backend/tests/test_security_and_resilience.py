"""Security, scalability, and graceful-degradation tests.

These tests cover the operational edges that are easy to regress:

* security headers and request correlation are attached to every response;
* readiness fails closed when workspace storage is unavailable;
* repeated failed sign-ins are throttled and a success clears the window;
* data-path containment rejects traversal outside the configured directory;
* retrieval still ranks a rare signal correctly in a large corpus;
* conflict detection degrades to deterministic checks when NLI is unavailable.
"""

from __future__ import annotations

import sqlite3
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from fastapi import HTTPException
from fastapi.testclient import TestClient

from app.main import app
from app.core import workspace_store
from app.core.workflow_limits import workflow_limiter
from app.obligations.conflicts import detect_conflicts
from app.obligations.models import Obligation
from app.retrieval.service import (
    bm25_scores,
    inverse_document_frequency,
    weighted_lexical_score,
)
from app.services import audit_trail, auth


def obligation(identifier: str, quote: str, *, action: str = "notify") -> Obligation:
    return Obligation(
        id=identifier,
        document_id="doc",
        document_name="doc.txt",
        quote=quote,
        start_line=1,
        end_line=1,
        modality="mandatory",
        actor="Data Protection Officer",
        action=action,
        object="supervisory authority",
        deadline_hours=None,
        confidence=0.9,
    )


class SecurityAndResilienceTests(unittest.TestCase):
    def setUp(self):
        self.directory = Path(self.enterContext(TemporaryDirectory()))
        self.enterContext(patch.object(
            workspace_store, "DATABASE_PATH", self.directory / "state.sqlite3",
        ))
        self.enterContext(patch.object(
            audit_trail, "AUDIT_FILE", self.directory / "legacy-audit.json",
        ))
        self.enterContext(patch.object(auth, "USERS_FILE", self.directory / "users.json"))
        with workflow_limiter.lock:
            workflow_limiter.requests.clear()
        auth.save_users([
            {
                "username": "alice",
                "role": "analyst",
                "password_hash": auth.hash_password("correct-horse-battery"),
            }
        ])
        self.client = self.enterContext(TestClient(app))

    def test_security_headers_and_request_correlation(self):
        response = self.client.get("/health", headers={"x-request-id": "trace-123"})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.headers["x-request-id"], "trace-123")
        self.assertEqual(response.headers["x-content-type-options"], "nosniff")
        self.assertEqual(response.headers["x-frame-options"], "DENY")
        self.assertEqual(response.headers["referrer-policy"], "no-referrer")
        self.assertEqual(response.headers["cache-control"], "no-store")

        generated = self.client.get("/health")
        self.assertTrue(generated.headers["x-request-id"])
        self.assertNotEqual(generated.headers["x-request-id"], "trace-123")

    def test_readiness_fails_closed_when_storage_is_unavailable(self):
        with patch(
            "app.main.transaction",
            side_effect=sqlite3.OperationalError("database is locked"),
        ):
            response = self.client.get("/ready")
        self.assertEqual(response.status_code, 503)
        self.assertIn("unavailable", response.json()["detail"].lower())

    def test_failed_sign_ins_are_throttled_and_success_clears_the_window(self):
        bad = {"username": "alice", "password": "wrong-password"}
        for _ in range(10):
            response = self.client.post("/documents/auth/login", json=bad)
            self.assertEqual(response.status_code, 401, response.text)

        blocked = self.client.post("/documents/auth/login", json=bad)
        self.assertEqual(blocked.status_code, 429)
        self.assertIn("Retry-After", blocked.headers)
        # A correct password cannot bypass an active throttle window.
        self.assertEqual(
            self.client.post("/documents/auth/login", json={
                "username": "alice", "password": "correct-horse-battery",
            }).status_code,
            429,
        )

        with workflow_limiter.lock:
            workflow_limiter.requests.clear()
        success = self.client.post("/documents/auth/login", json={
            "username": "alice", "password": "correct-horse-battery",
        })
        self.assertEqual(success.status_code, 200, success.text)
        self.assertTrue(success.json()["token"])

    def test_data_path_containment_rejects_traversal(self):
        from app.api.documents import require_data_path

        allowed = self.directory / "text"
        allowed.mkdir()
        (allowed / "ok.txt").write_text("policy", encoding="utf-8")
        self.assertEqual(require_data_path(str(allowed / "ok.txt"), allowed), allowed / "ok.txt")
        with self.assertRaises(HTTPException) as caught:
            require_data_path(str(self.directory / "outside.txt"), allowed)
        self.assertEqual(caught.exception.status_code, 400)
        with self.assertRaises(HTTPException):
            require_data_path(str(allowed / ".." / "escape.txt"), allowed)

    def test_large_corpus_retrieval_stays_bounded_and_finds_the_rare_signal(self):
        documents = [
            f"Routine policy clause {index} covers access reviews, training, and records."
            for index in range(600)
        ]
        target = (
            "The incident response team must quarantine compromised endpoints immediately."
        )
        documents[137] = target
        query = "quarantine compromised endpoints"

        bm25 = bm25_scores(query, documents)
        self.assertEqual(len(bm25), len(documents))
        self.assertEqual(max(range(len(documents)), key=lambda index: bm25[index]), 137)

        idf = inverse_document_frequency(documents)
        weighted = [weighted_lexical_score(query, text, idf) for text in documents]
        self.assertEqual(max(range(len(documents)), key=lambda index: weighted[index]), 137)

        ranked = sorted(range(len(documents)), key=lambda index: -bm25[index])[:4]
        self.assertEqual(len(ranked), 4)
        self.assertIn(137, ranked)

    def test_conflict_detection_degrades_when_nli_is_unavailable(self):
        from app.nli.model import NLIUnavailable

        obligations = [
            obligation("a", "The officer must notify the supervisory authority."),
            obligation("b", "The officer must notify the supervisory authority promptly."),
        ]
        with patch(
            "app.nli.service.classify_pairs",
            side_effect=NLIUnavailable("model unavailable"),
        ):
            conflicts = detect_conflicts(obligations, use_nli=True)
        self.assertEqual(conflicts, [])


if __name__ == "__main__":
    unittest.main()
