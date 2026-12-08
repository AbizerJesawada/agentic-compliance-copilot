import csv
import io
import unittest
from datetime import datetime, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
from uuid import uuid4

from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.api.access import current_user
from app.api.vendor_promises import router
from app.core import workspace_store
from app.services import assurance_store, audit_trail, document_registry
from app.services.vendor_promises import evaluate


class VendorPromiseTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.enterContext(patch.object(workspace_store, "DATABASE_PATH", self.root / "state.sqlite3"))
        self.enterContext(patch.object(document_registry, "REGISTRY_FILE", self.root / "legacy.json"))
        self.enterContext(patch.object(audit_trail, "AUDIT_FILE", self.root / "audit.json"))
        self.user = {"username": "alice", "role": "analyst"}
        self.app = FastAPI()
        self.app.include_router(router)
        self.app.dependency_overrides[current_user] = lambda: self.user
        self.client = self.enterContext(TestClient(self.app))
        self.contract = self.document("contract.txt", "The vendor must respond to support requests within 4 hours.")
        self.body = {"vendor_name": "Synthetic Supplier", "title": "Support response time", "scope": "vendor:synthetic/support",
                     "metric": "response_hours", "threshold_hours": 4,
                     "contract_document_id": self.contract["id"], "contract_quote": "The vendor must respond to support requests within 4 hours."}

    def document(self, name, text):
        path = self.root / (uuid4().hex + Path(name).suffix)
        path.write_text(text, encoding="utf-8")
        extracted = self.root / (uuid4().hex + ".txt")
        if name.endswith(".csv"):
            rows = csv.reader(io.StringIO(text))
            extracted.write_text("\n".join(" | ".join(row) for row in rows), encoding="utf-8")
        else:
            extracted.write_text(text, encoding="utf-8")
        return document_registry.register_document(name, path.name, path, extracted, None, path.stat().st_size, len(text), "alice")

    def proposed(self):
        response = self.client.post("/vendor-promises", json=self.body)
        self.assertEqual(response.status_code, 201, response.text)
        return response.json()

    def approved(self):
        record = self.proposed()
        self.user = {"username": "reviewer", "role": "reviewer"}
        response = self.client.post(f"/vendor-promises/{record['id']}/review", json={
            "decision": "approved", "note": "Verified the encoded elapsed-hours commitment.", "expected_revision": 1,
        })
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()

    def test_owner_scope_quote_validation_and_separation_of_duty(self):
        record = self.proposed()
        self.user = {"username": "bob", "role": "analyst"}
        self.assertEqual(self.client.get(f"/vendor-promises/{record['id']}").status_code, 404)
        self.assertEqual(self.client.get("/vendor-promises").json(), {"records": []})
        self.user = {"username": "alice", "role": "admin"}
        self.assertEqual(self.client.post(f"/vendor-promises/{record['id']}/review", json={
            "decision": "approved", "note": "I cannot approve my own request.", "expected_revision": 1,
        }).status_code, 403)
        self.assertEqual(self.client.post("/vendor-promises", json={**self.body, "contract_quote": "An invented contractual obligation."}).status_code, 422)

    def test_revision_conflict_and_audit_snapshots(self):
        record = self.proposed()
        self.user = {"username": "reviewer", "role": "reviewer"}
        response = self.client.post(f"/vendor-promises/{record['id']}/review", json={
            "decision": "approved", "note": "Reviewed source", "expected_revision": 2,
        })
        self.assertEqual(response.status_code, 409)
        with workspace_store.transaction() as db:
            events = db.execute("SELECT revision,action FROM assurance_events WHERE record_id=?", (record["id"],)).fetchall()
        self.assertEqual(events, [(1, "vendor_promise.proposed")])

    def test_response_deadlines_timezone_and_missing_completion(self):
        promise = self.approved()
        source = self.document("events.csv", "event_id,opened_at,responded_at\n"
            "OK,2026-11-01T10:00:00Z,2026-11-01T14:00:00Z\n"
            "LATE,2026-11-02T10:00:00+02:00,2026-11-02T15:00:00+02:00\n"
            "MISSING,2026-11-03T10:00:00Z,\n")
        response = self.client.post(f"/vendor-promises/{promise['id']}/evaluate", json={
            "evidence_document_id": source["id"], "period_start": "2026-11-01", "period_end": "2026-11-30",
        })
        self.assertEqual(response.status_code, 201, response.text)
        report = response.json()["data"]
        self.assertEqual(report["totals"], {"pass": 1, "fail": 2, "unknown": 0})
        self.assertEqual(report["status"], "fail")
        self.assertFalse(report["coverage_complete"])
        self.assertEqual(report["source_type"], "imported_unverified")
        self.assertEqual(report["rows"][0]["elapsed_hours"], 4.0)
        self.assertNotIn(str(self.root), str(report))

    def test_all_observed_passes_do_not_certify_vendor_population(self):
        promise = self.approved()
        source = self.document("events.csv", "event_id,opened_at,responded_at\nOK,2026-11-01T10:00:00Z,2026-11-01T11:00:00Z\n")
        report = evaluate(promise, source["id"], datetime(2026, 11, 1).date(), datetime(2026, 11, 30).date(),
                          observed_at=datetime(2026, 12, 1, tzinfo=timezone.utc))
        self.assertEqual(report["totals"]["pass"], 1)
        self.assertEqual(report["status"], "unknown")

    def test_period_boundary_excludes_later_completion(self):
        promise = self.approved()
        source = self.document("events.csv", "event_id,opened_at,responded_at\nEND,2026-11-30T23:00:00Z,2026-12-01T01:00:00Z\n")
        report = evaluate(promise, source["id"], datetime(2026, 11, 30).date(), datetime(2026, 11, 30).date(),
                          observed_at=datetime(2026, 12, 2, tzinfo=timezone.utc))
        self.assertEqual(report["rows"][0]["status"], "unknown")
        self.assertIsNone(report["rows"][0]["outcome_at"])

    def test_duplicate_naive_future_and_invalid_order_are_rejected(self):
        promise = self.approved()
        invalid = [
            "event_id,opened_at,responded_at\nD,2026-11-01T10:00:00Z,\nD,2026-11-02T10:00:00Z,\n",
            "event_id,opened_at,responded_at\nNAIVE,2026-11-01T10:00:00,\n",
            "event_id,opened_at,responded_at\nFUTURE,2099-11-01T10:00:00Z,\n",
            "event_id,opened_at,responded_at\nORDER,2026-11-01T10:00:00Z,2026-11-01T09:00:00Z\n",
        ]
        for text in invalid:
            with self.subTest(text=text):
                source = self.document("events.csv", text)
                response = self.client.post(f"/vendor-promises/{promise['id']}/evaluate", json={
                    "evidence_document_id": source["id"], "period_start": "2026-11-01", "period_end": "2026-11-30",
                })
                self.assertEqual(response.status_code, 422, response.text)

    def test_pending_promise_cannot_be_evaluated(self):
        promise = self.proposed()
        source = self.document("events.csv", "event_id,opened_at,responded_at\n")
        response = self.client.post(f"/vendor-promises/{promise['id']}/evaluate", json={
            "evidence_document_id": source["id"], "period_start": "2026-11-01", "period_end": "2026-11-30",
        })
        self.assertEqual(response.status_code, 409)

    def test_nonfinite_or_conflicting_metric_parameters_rejected(self):
        for change in ({"threshold_hours": -1}, {"threshold_hours": None},
                       {"due_at": "2026-12-10T00:00:00Z"},
                       {"metric": "delivery_date", "threshold_hours": None, "due_at": "2026-12-10T00:00:00"}):
            self.assertEqual(self.client.post("/vendor-promises", json={**self.body, **change}).status_code, 422)


if __name__ == "__main__":
    unittest.main()
