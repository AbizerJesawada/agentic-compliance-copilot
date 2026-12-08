import copy
import json
import io
import os
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from fastapi import FastAPI
from fastapi.testclient import TestClient
from pydantic import ValidationError

from app.api import live_evidence as api
from app.core import workspace_store
from app.services import audit_trail, auth, live_evidence as live

SAMPLE = Path(__file__).resolve().parents[2] / "sample-data" / "live-evidence-demo.json"


def sample():
    return json.loads(SAMPLE.read_text(encoding="utf-8"))


def evaluate(body):
    request = live.ImportRequest.model_validate(body)
    return live.evaluate(request, request.fixture, "imported_unverified")


class LiveEvaluationTests(unittest.TestCase):
    def test_recorded_fixture_and_time_separation(self):
        data = evaluate(sample())
        self.assertEqual([c["status"] for c in data["checks"]], ["pass", "pass", "fail"])
        self.assertEqual(data["source_type"], "imported_unverified")
        self.assertNotEqual(data["collected_at"], data["evidence"][0]["observed_at"])
        self.assertEqual(data["checks"][2]["evidence_ids"], ["pr-1", "pr-2"])

    def test_latest_non_author_and_no_after_merge_approval(self):
        body = sample()
        body["required_approvals"] = 1
        pr = body["fixture"]["pull_requests"][0]
        body["fixture"]["pull_requests"] = [pr]
        pr["reviews"] = [
            {"id": 1, "reviewer": "alice", "state": "APPROVED", "submitted_at": "2025-01-14T00:00:00Z"},
            {"id": 2, "reviewer": "bob", "state": "APPROVED", "submitted_at": "2025-01-14T00:00:00Z"},
            {"id": 3, "reviewer": "Bob", "state": "CHANGES_REQUESTED", "submitted_at": "2025-01-14T01:00:00Z"},
            {"id": 4, "reviewer": "carol", "state": "APPROVED", "submitted_at": "2025-01-16T00:00:00Z"},
        ]
        self.assertEqual(evaluate(body)["checks"][2]["status"], "fail")
        pr["reviews"][2]["state"] = "APPROVED"
        self.assertEqual(evaluate(body)["checks"][2]["status"], "pass")
        body["fixture"]["observed_at"] = "2025-01-14T00:00:00Z"
        self.assertEqual(evaluate(body)["checks"][2]["status"], "unknown")

    def test_latest_decisive_review_comments_and_dismissal_ambiguity(self):
        body = sample()
        body["required_approvals"] = 1
        pr = body["fixture"]["pull_requests"][0]
        body["fixture"]["pull_requests"] = [pr]
        pr["reviews"] = [
            {"id": 1, "reviewer": "bob", "state": "APPROVED", "submitted_at": "2025-01-14T00:00:00Z"},
            {"id": 2, "reviewer": "Bob", "state": "COMMENTED", "submitted_at": "2025-01-14T01:00:00Z"},
        ]
        self.assertEqual(evaluate(body)["checks"][2]["status"], "pass")
        # Provider order cannot determine the latest decisive decision.
        pr["reviews"].reverse()
        self.assertEqual(evaluate(body)["checks"][2]["status"], "pass")
        pr["reviews"][0]["state"] = "CHANGES_REQUESTED"
        self.assertEqual(evaluate(body)["checks"][2]["status"], "fail")
        for state in ("DISMISSED", "PENDING"):
            pr["reviews"][0]["state"] = state
            self.assertEqual(evaluate(body)["checks"][2]["status"], "unknown")
        # A comment alone is not an approval, nor does it clear change requests.
        pr["reviews"] = [{"id": 3, "reviewer": "bob", "state": "COMMENTED", "submitted_at": "2025-01-14T01:00:00Z"}]
        self.assertEqual(evaluate(body)["checks"][2]["status"], "fail")
        pr["reviews"].append({"id": 4, "reviewer": "bob", "state": "CHANGES_REQUESTED", "submitted_at": "2025-01-14T00:00:00Z"})
        self.assertEqual(evaluate(body)["checks"][2]["status"], "fail")
        pr["reviews_complete"] = False
        self.assertEqual(evaluate(body)["checks"][2]["status"], "unknown")

    def test_missing_ambiguous_and_incomplete_unknown(self):
        for modify in (lambda f: f.update(coverage_complete=False),
                       lambda f: f["pull_requests"][0].update(reviews_complete=False)):
            body = sample()
            modify(body["fixture"])
            result = evaluate(body)
            self.assertFalse(result["coverage_complete"])
            self.assertEqual([c["status"] for c in result["checks"]], ["pass", "pass", "unknown"])
        body = sample()
        body["fixture"]["branch"] = {"required_approving_review_count": None, "allow_force_pushes": None}
        self.assertEqual([c["status"] for c in evaluate(body)["checks"][:2]], ["unknown", "unknown"])
        body["fixture"]["pull_requests"] = []
        self.assertEqual(evaluate(body)["checks"][2]["status"], "unknown")
        body = sample()
        r = copy.deepcopy(body["fixture"]["pull_requests"][0]["reviews"][0])
        r.update(id=50, state="CHANGES_REQUESTED")
        body["fixture"]["pull_requests"][0]["reviews"].append(r)
        self.assertEqual(evaluate(body)["checks"][2]["status"], "unknown")

    def test_strict_import_urls_types_duplicates_and_bounds(self):
        mutations = [
            lambda b: b.update(repository="https://evil.example/a/b"),
            lambda b: b.update(repository="owner/.."),
            lambda b: b.update(branch="../../private"),
            lambda b: b.update(provider_url="https://evil.example"),
            lambda b: b.update(required_approvals=True),
            lambda b: b.update(period_end="2099-01-01T00:00:00Z"),
            lambda b: b.update(period_start="2025-01-01T00:00:00"),
            lambda b: b["fixture"].update(observed_at="2099-01-01T00:00:00Z"),
            lambda b: b["fixture"].update(coverage_complete="true"),
            lambda b: b["fixture"]["pull_requests"].append(b["fixture"]["pull_requests"][0]),
            lambda b: b["fixture"]["pull_requests"][0]["reviews"].append(b["fixture"]["pull_requests"][0]["reviews"][0]),
            lambda b: b["fixture"].update(pull_requests=b["fixture"]["pull_requests"] * 51),
        ]
        for mutate in mutations:
            body = sample()
            mutate(body)
            with self.assertRaises(ValidationError):
                live.ImportRequest.model_validate(body)

    def test_provider_partial_error_never_echoes_secrets(self):
        body = sample()
        body.pop("fixture")
        branch = {"required_pull_request_reviews": {"required_approving_review_count": 2}, "allow_force_pushes": {"enabled": False}}
        with patch.dict(os.environ, {"COMPLIANCE_GITHUB_TOKEN": "ghp_SUPER_SECRET"}), patch.object(live.GitHub, "get", return_value=(branch, False)), patch.object(live.GitHub, "pages", side_effect=RuntimeError("ghp_SUPER_SECRET response body")):
            result = live.collect(live.ScopeRequest.model_validate(body))
        self.assertEqual(len(result["evidence"]), 1)
        self.assertNotIn("SUPER_SECRET", json.dumps(result))
        self.assertFalse(result["coverage_complete"])
        self.assertEqual([c["status"] for c in result["checks"]], ["pass", "pass", "unknown"])

    def test_review_permission_failure_preserves_pr_trace(self):
        body = sample()
        body.pop("fixture")
        raw = {"number": 1, "merged_at": "2025-01-15T00:00:00Z", "user": {"login": "alice"}, "base": {"ref": "main"}}
        with patch.dict(os.environ, {"COMPLIANCE_GITHUB_TOKEN": "secret"}), patch.object(live.GitHub, "get", return_value=({}, False)), patch.object(live.GitHub, "pages", side_effect=[([raw], True), PermissionError("secret")]):
            result = live.collect(live.ScopeRequest.model_validate(body))
        pr = next(e for e in result["evidence"] if e["kind"] == "merged_pull_request")
        self.assertEqual(pr["number"], 1)
        self.assertFalse(pr["reviews_complete"])
        self.assertTrue(all(c["status"] == "unknown" for c in result["checks"]))

    def test_bot_pr_with_unreadable_reviews_does_not_drop_later_pr(self):
        body = sample()
        body.pop("fixture")
        raw = {"number": 1, "merged_at": "2025-01-15T00:00:00Z", "user": {"login": "dependabot[bot]"}, "base": {"ref": "main"}}
        later = {**raw, "number": 2, "user": {"login": "alice"}}
        review = {"id": 7, "user": {"login": "ci-checks[bot]"}, "state": "APPROVED", "submitted_at": "2025-01-14T00:00:00Z"}
        branch = {"required_pull_request_reviews": {"required_approving_review_count": 1}, "allow_force_pushes": {"enabled": False}}
        with patch.dict(os.environ, {"COMPLIANCE_GITHUB_TOKEN": "ghp_SECRET"}), patch.object(live.GitHub, "get", return_value=(branch, False)), patch.object(live.GitHub, "pages", side_effect=[([raw, later], True), PermissionError("ghp_SECRET"), ([review], True)]):
            result = live.collect(live.ScopeRequest.model_validate(body))
        self.assertFalse(result["coverage_complete"])
        self.assertEqual([c["status"] for c in result["checks"]], ["fail", "pass", "unknown"])
        self.assertEqual(result["checks"][2]["evidence_ids"], ["pr-1", "pr-2"])
        _, first, second = result["evidence"]
        self.assertEqual((first["author"], first["reviews_complete"]), ("dependabot[bot]", False))
        self.assertEqual((second["reviews"][0]["reviewer"], second["reviews_complete"]), ("ci-checks[bot]", True))
        self.assertEqual(result["errors"], ["pr_1_reviews_unavailable"])
        self.assertNotIn("ghp_SECRET", json.dumps(result))

    def test_branch_failure_does_not_suppress_complete_pr_observation(self):
        body = sample()
        body.pop("fixture")
        raw = {"number": 1, "merged_at": "2025-01-15T00:00:00Z", "user": {"login": "alice"}, "base": {"ref": "main"}}
        with patch.dict(os.environ, {"COMPLIANCE_GITHUB_TOKEN": "secret"}), patch.object(live.GitHub, "get", side_effect=PermissionError()), patch.object(live.GitHub, "pages", side_effect=[([raw], True), ([], True)]):
            result = live.collect(live.ScopeRequest.model_validate(body))
        self.assertFalse(result["coverage_complete"])
        self.assertEqual([c["status"] for c in result["checks"]], ["unknown", "unknown", "fail"])

    def test_provider_pagination_incomplete_and_duplicates_unknown(self):
        body = sample()
        body.pop("fixture")
        raw = {"number": 1, "merged_at": "2025-01-15T00:00:00Z", "user": {"login": "alice"}, "base": {"ref": "main"}}
        review = {"id": 1, "user": {"login": "bob"}, "state": "APPROVED", "submitted_at": "2025-01-14T00:00:00Z"}
        branch = {"required_pull_request_reviews": {"required_approving_review_count": 2}, "allow_force_pushes": {"enabled": False}}
        for pages in ([( [raw], False), ([review], True)], [([raw], True), ([review], False)], [([raw, raw], True), ([review], True), ([review], True)]):
            with patch.dict(os.environ, {"COMPLIANCE_GITHUB_TOKEN": "secret"}), patch.object(live.GitHub, "get", return_value=(branch, False)), patch.object(live.GitHub, "pages", side_effect=pages):
                result = live.collect(live.ScopeRequest.model_validate(body))
            self.assertFalse(result["coverage_complete"])
            self.assertEqual([c["status"] for c in result["checks"]], ["pass", "pass", "unknown"])

    def test_all_full_pages_without_link_remain_incomplete(self):
        client = live.GitHub("not-a-real-token")
        with patch.object(client, "get", return_value=([{}] * 30, False)) as get:
            rows, complete = client.pages("/repos/a/b/pulls?state=closed")
        self.assertFalse(complete)
        self.assertEqual(len(rows), 100)
        self.assertEqual(get.call_count, 4)

    def test_fixed_host_response_bytes_request_budget_and_secret_projection(self):
        class Response(io.BytesIO):
            headers = {}
        client = live.GitHub("ghpSECRET")
        with patch.object(client.opener, "open", return_value=Response(b"{}")) as opener:
            self.assertEqual(client.get("/repos/a/b"), ({}, False))
        request = opener.call_args.args[0]
        self.assertEqual(request.full_url, "https://api.github.com/repos/a/b")
        with patch.object(client.opener, "open", return_value=Response(b"x" * 524289)):
            with self.assertRaises(live.ProviderFailure):
                client.get("/repos/a/b")
        client.requests = 20
        with self.assertRaises(live.ProviderFailure):
            client.get("/repos/a/b")
        body = sample()
        body.pop("fixture")
        raw = {"number": 1, "merged_at": "2025-01-15T00:00:00Z", "user": {"login": "ghpSECRET"}, "base": {"ref": "main"}}
        with patch.dict(os.environ, {"COMPLIANCE_GITHUB_TOKEN": "ghpSECRET"}), patch.object(live.GitHub, "get", return_value=({}, False)), patch.object(live.GitHub, "pages", side_effect=[([raw], True), ([], True)]):
            result = live.collect(live.ScopeRequest.model_validate(body))
        self.assertNotIn("ghpSECRET", json.dumps(result))
        self.assertIn("[REDACTED]", json.dumps(result))

    def test_no_credentials_no_network_and_redirects_rejected(self):
        body = sample()
        body.pop("fixture")
        with patch.dict(os.environ, {}, clear=True), patch.object(live.GitHub, "get", side_effect=AssertionError("network")):
            result = live.collect(live.ScopeRequest.model_validate(body))
        self.assertEqual(result["errors"], ["credential_not_configured"])
        with self.assertRaises(live.ProviderFailure):
            live.NoRedirect().redirect_request(None, None, 302, "", {}, "https://evil.example")


class LiveApiTests(unittest.TestCase):
    def setUp(self):
        folder = Path(self.enterContext(TemporaryDirectory(dir="C:/Project")))
        self.enterContext(patch.object(workspace_store, "DATABASE_PATH", folder / "state.sqlite3"))
        self.enterContext(patch.object(audit_trail, "AUDIT_FILE", folder / "legacy.json"))
        self.enterContext(patch.object(auth, "USERS_FILE", folder / "users.json"))
        auth.save_users([{"username": name, "role": role} for name, role in
                         (("alice", "analyst"), ("robin", "reviewer"), ("admin", "admin"))])
        app = FastAPI()
        app.include_router(api.router)
        self.client = self.enterContext(TestClient(app))
        self.network = self.enterContext(patch.object(live.GitHub, "get", side_effect=AssertionError("offline test")))

    def headers(self, name):
        return {"Authorization": "Bearer " + auth.create_token(name, {"alice": "analyst", "robin": "reviewer", "admin": "admin"}[name])}

    def test_roles_snapshot_owner_scope_and_audit(self):
        self.assertEqual(self.client.get("/live-evidence/runs").status_code, 401)
        self.assertEqual(self.client.post("/live-evidence/import", json=sample(), headers=self.headers("alice")).status_code, 403)
        body = sample()
        created = self.client.post("/live-evidence/import", json=body, headers=self.headers("robin"))
        self.assertEqual(created.status_code, 201, created.text)
        record = created.json()
        self.assertEqual(record["kind"], "live_run")
        self.assertEqual(record["revision"], 1)
        self.assertEqual(record["data"]["source_type"], "imported_unverified")
        url = "/live-evidence/runs/" + record["id"]
        self.assertEqual(self.client.get(url, headers=self.headers("robin")).json(), record)
        self.assertEqual(self.client.get(url, headers=self.headers("alice")).status_code, 404)
        self.assertEqual(self.client.get("/live-evidence/runs", headers=self.headers("alice")).json(), {"records": []})
        self.assertEqual(len(self.client.get("/live-evidence/runs", headers=self.headers("admin")).json()["records"]), 1)
        self.assertEqual(audit_trail.list_audit_entries()[0]["action"], "live_evidence.imported")
        with workspace_store.transaction() as db:
            snapshot = db.execute("SELECT data FROM assurance_events WHERE record_id=?", (record["id"],)).fetchone()
        self.assertEqual(json.loads(snapshot[0]), record["data"])
        self.network.assert_not_called()

    def test_collect_roles_and_throttle(self):
        payload = sample()
        payload.pop("fixture")
        self.assertEqual(self.client.post("/live-evidence/collect", json=payload, headers=self.headers("alice")).status_code, 403)
        with patch.dict(os.environ, {}, clear=True), patch("app.api.access.workflow_limiter.retry_after", return_value=0):
            result = self.client.post("/live-evidence/collect", json=payload, headers=self.headers("admin"))
        self.assertEqual(result.status_code, 201, result.text)
        self.assertFalse(result.json()["data"]["coverage_complete"])
        with patch("app.api.access.workflow_limiter.retry_after", return_value=42):
            result = self.client.post("/live-evidence/collect", json=payload, headers=self.headers("admin"))
        self.assertEqual(result.status_code, 429)
        self.assertEqual(result.headers["Retry-After"], "42")

    def test_bad_fixture_is_not_persisted(self):
        body = sample()
        body["fixture"]["provider_url"] = "https://evil.example?token=NEVER_ECHO_SECRET"
        body["token"] = "NEVER_ECHO_SECRET"
        response = self.client.post("/live-evidence/import", json=body, headers=self.headers("robin"))
        self.assertEqual(response.status_code, 422)
        self.assertNotIn("NEVER_ECHO_SECRET", response.text)
        self.assertEqual(self.client.get("/live-evidence/runs", headers=self.headers("robin")).json(), {"records": []})
