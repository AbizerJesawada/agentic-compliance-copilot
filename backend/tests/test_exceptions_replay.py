"""Isolated API/transaction tests; no live GitHub, model, or root app required."""
from datetime import date, datetime, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.api.access import current_user
from app.api import exceptions, compliance_replay
from app.core import workspace_store
from app.core.workspace_store import transaction
from app.services import assurance_store as store, audit_trail


class ExceptionsReplayTests(unittest.TestCase):
    def setUp(self):
        base = Path(__file__).resolve().parents[2] / "tmp"
        base.mkdir(exist_ok=True)
        self.folder = Path(self.enterContext(TemporaryDirectory(dir=base)))
        self.enterContext(patch.object(workspace_store, "DATABASE_PATH", self.folder / "state.sqlite3"))
        self.enterContext(patch.object(audit_trail, "AUDIT_FILE", self.folder / "audit.json"))
        self.enterContext(patch("app.services.exceptions.today", return_value=date(2025, 1, 10)))
        self.path = self.folder / "source.txt"
        self.path.write_text("Policy exact text. Compensating daily review.", encoding="utf-8")
        self.document = {"id": "doc", "original_filename": "source.txt", "version": 2,
                         "extracted_text_path": str(self.path)}
        self.enterContext(patch.object(store, "get_document", side_effect=lambda key: self.document if key == "doc" else None))
        self.user = {"username": "alice", "role": "analyst"}
        self.app = FastAPI()
        self.app.include_router(exceptions.router)
        self.app.include_router(compliance_replay.router)
        self.app.dependency_overrides[current_user] = lambda: self.user
        self.client = self.enterContext(TestClient(self.app))
        self.payload = {"control_key": "review", "scope": {"repository": "org/repo", "branch": "main"},
                        "reason": "Migration", "compensating_control": "Daily review",
                        "source_document_id": "doc", "source_quote": "Compensating daily review.",
                        "valid_from": "2025-01-01", "expires_on": "2025-01-20"}

    def reviewer(self, name="robin", role="reviewer"):
        self.user = {"username": name, "role": role}

    def create(self):
        with patch.object(store, "utcnow", return_value="2025-01-10T10:00:00+00:00"):
            response = self.client.post("/exceptions", json=self.payload)
        self.assertEqual(response.status_code, 201, response.text)
        return response.json()

    def approve(self, identifier, revision=1):
        with patch.object(store, "utcnow", return_value="2025-01-11T10:00:00+00:00"):
            response = self.client.post(f"/exceptions/{identifier}/approve", json={"expected_revision": revision, "note": "Checked"})
        return response

    def policy(self, start="2025-01-01", end="2025-02-01", timestamp="2025-01-09T10:00:00+00:00"):
        with patch.object(store, "utcnow", return_value=timestamp):
            response = self.client.post("/compliance-replay/policies", json={
                "document_id": "doc", "document_version": 2, "series_key": "security",
                "scope": self.payload["scope"], "valid_from": start, "valid_until": end})
        self.assertEqual(response.status_code, 201, response.text)
        return response.json()

    def replay(self, as_of="2025-01-12", known_at="2025-01-12T23:59:59Z", scope=None):
        response = self.client.post("/compliance-replay", json={
            "as_of": as_of, "known_at": known_at, "scope": self.payload["scope"] if scope is None else scope})
        self.assertEqual(response.status_code, 201, response.text)
        return response.json()["data"]

    def test_scope_roles_and_self_review_even_admin(self):
        record = self.create()
        self.user = {"username": "bob", "role": "analyst"}
        self.assertEqual(self.client.get("/exceptions").json(), {"records": []})
        self.assertEqual(self.client.get("/exceptions/" + record["id"]).status_code, 404)
        self.assertEqual(self.approve(record["id"]).status_code, 403)
        self.reviewer("alice", "admin")
        self.assertEqual(self.approve(record["id"]).status_code, 403)
        self.reviewer()
        updated = self.approve(record["id"])
        self.assertEqual(updated.status_code, 200, updated.text)
        self.assertEqual(updated.json()["revision"], 2)
        self.assertEqual(updated.json()["data"]["derived_state"], "expiring")
        self.assertEqual(self.approve(record["id"]).status_code, 409)
        self.app.dependency_overrides.clear()
        self.assertEqual(self.client.get("/exceptions").status_code, 401)
        self.assertEqual(self.client.get("/compliance-replay").status_code, 401)

    def test_expiry_boundaries_and_no_mutation_or_expired_approval(self):
        for changes in ({"expires_on": "2025-01-09"}, {"expires_on": "2026-01-01"},
                        {"scope": " "}, {"source_quote": "not an exact quote"}):
            response = self.client.post("/exceptions", json={**self.payload, **changes})
            self.assertEqual(response.status_code, 422, response.text)
        record = self.create()
        self.reviewer()
        with patch("app.services.exceptions.today", return_value=date(2025, 1, 21)):
            self.assertEqual(self.approve(record["id"]).status_code, 409)
        self.assertEqual(self.approve(record["id"]).status_code, 200)
        with patch("app.services.exceptions.today", return_value=date(2025, 1, 21)):
            self.assertEqual(self.client.get("/exceptions/" + record["id"]).json()["data"]["derived_state"], "expired")
        self.assertEqual(self.client.patch("/exceptions/" + record["id"], json={"expires_on": "2025-02-01"}).status_code, 405)
        self.user = {"username": "alice", "role": "analyst"}
        renewed = self.client.post("/exceptions", json={**self.payload, "renews_exception_id": record["id"],
                                                        "valid_from": "2025-01-21", "expires_on": "2025-02-01"})
        self.assertEqual(renewed.status_code, 201, renewed.text)
        self.assertEqual(renewed.json()["data"]["status"], "pending_review")

    def test_atomic_audit_and_revision_revoke(self):
        record = self.create()
        self.reviewer()
        with patch.object(store, "append_audit", side_effect=RuntimeError("audit unavailable")):
            with self.assertRaises(RuntimeError):
                self.approve(record["id"])
        self.assertEqual(self.client.get("/exceptions/" + record["id"]).json()["revision"], 1)
        self.assertEqual(self.approve(record["id"]).status_code, 200)
        endpoint = "/exceptions/" + record["id"] + "/revoke"
        self.assertEqual(self.client.post(endpoint, json={"expected_revision": 1, "note": "Stop"}).status_code, 409)
        self.assertEqual(self.client.post(endpoint, json={"expected_revision": 2, "note": " "}).status_code, 422)
        with patch.object(store, "utcnow", return_value="2025-01-13T10:00:00+00:00"):
            revoked = self.client.post(endpoint, json={"expected_revision": 2, "note": "Risk changed"})
        self.assertEqual(revoked.status_code, 200, revoked.text)
        self.assertEqual(revoked.json()["revision"], 3)
        with transaction() as db:
            events = db.execute("SELECT revision FROM assurance_events WHERE record_id=? ORDER BY sequence", (record["id"],)).fetchall()
        self.assertEqual(events, [(1,), (2,), (3,)])
        before = self.replay()
        self.assertEqual(before["exceptions"][0]["revision"], 2)
        self.assertEqual(before["exceptions"][0]["coverage_state"], "covered_by_exception")
        after = self.replay(as_of="2025-01-14", known_at="2025-01-14T23:00:00Z")
        self.assertEqual(after["exceptions"][0]["coverage_state"], "not_covered")

    def test_known_at_prevents_hindsight_and_late_backdated_policy(self):
        record = self.create()
        self.reviewer()
        self.assertEqual(self.approve(record["id"]).status_code, 200)
        self.policy(timestamp="2025-01-15T10:00:00+00:00")
        before = self.replay(as_of="2025-01-10", known_at="2025-01-10T23:59:59Z")
        self.assertEqual(before["exceptions"][0]["revision"], 1)
        self.assertEqual(before["exceptions"][0]["coverage_state"], "not_covered")
        self.assertEqual(before["policy_state"], "unknown")
        later = self.replay(as_of="2025-01-10", known_at="2025-01-16T00:00:00Z")
        self.assertEqual(later["policy_state"], "known")
        self.assertEqual(later["exceptions"][0]["coverage_state"], "not_covered")
        offset = self.replay(known_at="2025-01-12T18:59:59-05:00")
        self.assertEqual(offset["known_at"], "2025-01-12T23:59:59+00:00")
        for cutoff in ("2025-01-12T00:00:00", "2099-01-01T00:00:00Z"):
            self.assertEqual(self.client.post("/compliance-replay", json={"as_of": "2025-01-12", "scope": "x", "known_at": cutoff}).status_code, 422)

    def test_policy_overlap_deleted_source_and_report_immutability(self):
        self.reviewer()
        first = self.policy()
        self.policy(start="2025-01-10", end="2025-01-20")
        # Registry/source no longer exists; replay must use historical snapshots.
        self.document = None
        self.path.unlink()
        data = self.replay()
        self.assertEqual(data["status"], "ambiguous")
        self.assertEqual(len(data["policy_conflicts"]), 1)
        self.assertEqual(data["policies"][0]["data"]["source"]["text"], "Policy exact text. Compensating daily review.")
        self.assertEqual(len(first["data"]["source"]["sha256"]), 64)
        report = self.client.get("/compliance-replay").json()["records"][0]
        self.user = {"username": "bob", "role": "analyst"}
        self.assertEqual(self.client.get("/compliance-replay/" + report["id"]).status_code, 404)
        self.assertEqual(self.client.get("/compliance-replay").json(), {"records": []})
        self.assertEqual(self.client.get("/compliance-replay/policies").status_code, 403)

    def test_source_period_scope_and_point_in_time_not_period_proof(self):
        self.reviewer()
        with transaction() as db, patch.object(store, "utcnow", return_value="2025-01-11T10:00:00+00:00"):
            store.create_record(db, "live_run", "robin", {
                "scope": self.payload["scope"], "source_type": "github_api", "coverage_complete": True,
                "period_start": "2025-01-12T00:00:00Z", "period_end": "2025-01-13T00:00:00Z",
                "checks": [{"control_key": "branch_required_approvals", "status": "pass"},
                           {"control_key": "merged_pr_approvals", "status": "fail"}]}, "live_run.created")
            store.create_record(db, "vendor_evaluation", "robin", {
                "scope": self.payload["scope"], "period_start": "2025-01-01", "period_end": "2025-01-31",
                "source_type": "imported_unverified", "status": "unknown", "checks": []}, "vendor_evaluation.created")
        source = next(r for r in self.replay()["source_states"] if r["kind"] == "live_run")
        self.assertEqual([c["status"] for c in source["checks"]], ["unknown", "fail"])
        self.assertTrue(all(r["state"] == "unknown" for r in self.replay(scope="org/repo")["source_states"]))
        outside = self.replay(as_of="2025-02-02", known_at="2025-02-03T00:00:00Z")
        self.assertTrue(all(r["state"] == "unknown" for r in outside["source_states"]))

    def test_multi_day_aggregate_failure_is_not_projected_onto_earlier_day(self):
        self.reviewer()
        with transaction() as db, patch.object(store, "utcnow", return_value="2025-02-01T10:00:00+00:00"):
            for kind, start, end in (("live_run", "2025-01-01T00:00:00Z", "2025-02-01T00:00:00Z"),
                                     ("vendor_evaluation", "2025-01-01", "2025-01-31")):
                store.create_record(db, kind, "robin", {
                    "scope": self.payload["scope"], "source_type": "github_api", "coverage_complete": True,
                    "period_start": start, "period_end": end, "status": "fail",
                    "checks": [{"control_key": "merged_pr_approvals", "status": "fail"}],
                    "rows": [{"event_at": "2025-01-30T12:00:00Z", "status": "fail"}]}, kind + ".created")
        projected = self.replay(as_of="2025-01-02", known_at="2025-02-02T00:00:00Z")
        for source in projected["source_states"]:
            self.assertEqual(source["state"], "unknown")
            self.assertTrue(all(check["status"] == "unknown" for check in source["checks"]))
            self.assertEqual(source["data_semantics"], "original_source_snapshot_not_day_verdict")
            self.assertIn("broader interval", source["reason"])

    def test_policy_version_and_explicit_dates_and_rejection(self):
        self.reviewer()
        request = {"document_id": "doc", "document_version": 1, "series_key": "x", "scope": "x", "valid_from": "2025-01-01"}
        self.assertEqual(self.client.post("/compliance-replay/policies", json=request).status_code, 409)
        self.assertEqual(self.client.post("/compliance-replay/policies", json={**request, "document_version": 2, "valid_until": "2024-12-31"}).status_code, 422)
        record = self.create()  # reviewer may propose, but another reviewer must decide
        self.assertEqual(self.client.post(f"/exceptions/{record['id']}/reject", json={"expected_revision": 1, "note": "No"}).status_code, 403)
        self.reviewer("charlie")
        rejected = self.client.post(f"/exceptions/{record['id']}/reject", json={"expected_revision": 1, "note": "No"})
        self.assertEqual(rejected.status_code, 200)
        self.assertEqual(rejected.json()["data"]["status"], "rejected")
        self.assertEqual(self.approve(record["id"], revision=2).status_code, 409)

    def test_real_registry_snapshot_does_not_nest_write_transactions(self):
        from app.services import document_registry
        with patch.object(document_registry, "REGISTRY_FILE", self.folder / "no-legacy.json"):
            document = document_registry.register_document(
                "real.txt", "real.txt", self.path, self.path, None,
                self.path.stat().st_size, 44, "alice")
            # Exercise the actual SQLite-backed registry, not the fixture lambda.
            with patch.object(store, "get_document", new=document_registry.get_document):
                proposed = self.client.post("/exceptions", json={
                    **self.payload, "source_document_id": document["id"]})
                self.assertEqual(proposed.status_code, 201, proposed.text)
                self.reviewer()
                policy = self.client.post("/compliance-replay/policies", json={
                    "document_id": document["id"], "document_version": document["version"],
                    "series_key": "real-policy", "scope": self.payload["scope"],
                    "valid_from": "2025-01-01"})
                self.assertEqual(policy.status_code, 201, policy.text)
                self.assertEqual(policy.json()["data"]["source"]["text"], self.path.read_text(encoding="utf-8"))


if __name__ == "__main__":
    unittest.main()
