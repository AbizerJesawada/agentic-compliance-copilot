import hashlib
import json
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.api.access import current_user
from app.api.auditor_room import router, PUBLIC_HEADERS
from app.core import workspace_store
from app.core.config import settings
from app.core.workflow_limits import workflow_limiter
from app.services import assurance_store, audit_trail, auditor_room


class AuditorRoomTests(unittest.TestCase):
    def setUp(self):
        temp_root = Path(__file__).resolve().parents[2] / "tmp"
        temp_root.mkdir(exist_ok=True)
        folder = Path(self.enterContext(TemporaryDirectory(dir=temp_root)))
        self.enterContext(patch.object(workspace_store, "DATABASE_PATH", folder / "state.sqlite3"))
        self.enterContext(patch.object(audit_trail, "AUDIT_FILE", folder / "audit.json"))
        self.path = folder / "secret-owner-filename.txt"
        self.quote = "Secret Person email alice@example.com regex [a-z+( and Account 12345."
        self.path.write_text(self.quote, encoding="utf-8")
        self.enterContext(patch.object(assurance_store, "get_document", return_value={
            "id": "private-doc-id", "original_filename": self.path.name,
            "extracted_text_path": str(self.path), "status": "ready"}))
        self.app = FastAPI()
        self.app.include_router(router)
        self.user = {"username": "alice", "role": "analyst"}
        self.app.dependency_overrides[current_user] = lambda: self.user
        self.client = self.enterContext(TestClient(self.app))

    def draft(self, **overrides):
        item = {"document_id": "private-doc-id", "quote": self.quote,
                "redactions": ["Secret Person", "alice@example.com", "[a-z+(", "12345"], "suggest_emails": True}
        item.update(overrides)
        response = self.client.post("/auditor-room", json={"items": [item]})
        self.assertEqual(response.status_code, 201, response.text)
        return response.json()

    def publish(self, draft=None, max_views=100):
        draft = draft or self.draft()
        self.user = {"username": "reviewer", "role": "reviewer"}
        response = self.client.post(f"/auditor-room/{draft['id']}/publish", json={
            "expected_revision": draft["revision"], "note": "Manually inspected remaining text", "expires_in_hours": 24, "max_views": max_views})
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()

    def view(self, published, token=None):
        return self.client.get("/auditor-room/public/" + published["record"]["id"],
                               headers={"Authorization": "Bearer " + (token or published["token"])})

    def test_public_whitelist_no_raw_leak_and_literal_regex(self):
        draft = self.draft()
        self.assertEqual(draft["data"]["items"][0]["email_suggestions"], ["alice@example.com"])
        self.assertIn("[REDACTED]", draft["data"]["items"][0]["redacted_text"])
        published = self.publish(draft)
        # Public handler does not authenticate even when auth dependency fails.
        def fail_auth():
            raise AssertionError("public access attempted current_user")
        self.app.dependency_overrides[current_user] = fail_auth
        response = self.view(published)
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(set(response.json()), {"label", "items"})
        item = response.json()["items"][0]
        self.assertEqual(set(item), {"title", "text", "source_sha256"})
        self.assertEqual(item["source_sha256"], hashlib.sha256(self.quote.encode()).hexdigest())
        for secret in (self.quote, "Secret Person", "alice@example.com", "[a-z+(", "12345", "private-doc-id", self.path.name, str(self.path), "owner", "reviewer", published["token"]):
            self.assertNotIn(secret, response.text)
        for key, value in PUBLIC_HEADERS.items():
            self.assertEqual(response.headers[key], value)

    def test_owner_scope_and_roles(self):
        draft = self.draft()
        self.user = {"username": "bob", "role": "analyst"}
        self.assertEqual(self.client.get("/auditor-room").json(), {"records": []})
        self.assertEqual(self.client.get("/auditor-room/" + draft["id"]).status_code, 404)
        self.assertEqual(self.client.post(f"/auditor-room/{draft['id']}/publish", json={"expected_revision": 1, "note": "review"}).status_code, 403)
        self.user = {"username": "alice", "role": "admin"}
        self.assertEqual(self.client.post(f"/auditor-room/{draft['id']}/publish", json={"expected_revision": 1, "note": "review"}).status_code, 403)
        self.user = {"username": "reviewer", "role": "reviewer"}
        self.assertEqual(len(self.client.get("/auditor-room").json()["records"]), 1)

    def test_wrong_missing_expired_revoked_and_no_query_token(self):
        published = self.publish()
        url = "/auditor-room/public/" + published["record"]["id"]
        for suffix in ("", "?token=" + published["token"]):
            response = self.client.get(url + suffix)
            self.assertEqual(response.status_code, 404)
            self.assertEqual(response.headers["Cache-Control"], "no-store")
        self.assertEqual(self.view(published, "wrong").status_code, 404)
        self.assertEqual(self.client.get("/auditor-room/public/missing", headers={"Authorization": "Bearer wrong"}).status_code, 404)
        with workspace_store.transaction() as db:
            db.execute("UPDATE auditor_room_access SET expires_at=0")
        self.assertEqual(self.view(published).status_code, 404)
        with workspace_store.transaction() as db:
            db.execute("UPDATE auditor_room_access SET expires_at=9999999999")
        room_id = published["record"]["id"]
        response = self.client.post(f"/auditor-room/{room_id}/revoke", json={"expected_revision": 2, "note": "withdrawn"})
        self.assertEqual(response.json()["revision"], 3)
        self.assertEqual(self.view(published).status_code, 404)

    def test_concurrent_public_views_never_exceed_cap(self):
        published = self.publish(max_views=7)
        with ThreadPoolExecutor(max_workers=12) as pool:
            statuses = list(pool.map(lambda _: self.view(published).status_code, range(24)))
        self.assertEqual(statuses.count(200), 7)
        self.assertEqual(statuses.count(404), 17)
        with workspace_store.transaction() as db:
            self.assertEqual(db.execute("SELECT views FROM auditor_room_access").fetchone()[0], 7)

    def test_frozen_snapshot_and_no_tokens_in_generic_records_or_audit(self):
        published = self.publish()
        first = self.view(published).json()
        self.path.write_text("Changed original with new private content", encoding="utf-8")
        self.assertEqual(self.view(published).json(), first)
        with workspace_store.transaction() as db:
            for table in ("assurance_records", "assurance_events", "audit_events"):
                # Audit schema name is intentionally discovered in case of legacy naming.
                if not workspace_store.table_exists(db, table):
                    continue
                persisted = json.dumps(db.execute("SELECT * FROM " + table).fetchall())
                self.assertNotIn(published["token"], persisted)
                self.assertNotIn("#id=", persisted)
            token_hash = db.execute("SELECT token_sha256 FROM auditor_room_access").fetchone()[0]
            self.assertEqual(token_hash, hashlib.sha256(published["token"].encode()).hexdigest())
        self.assertNotIn("token", self.client.get("/auditor-room/" + published["record"]["id"]).text)

    def test_stale_publish_atomic_and_publish_only_once(self):
        draft = self.draft()
        self.user = {"username": "reviewer", "role": "reviewer"}
        url = f"/auditor-room/{draft['id']}/publish"
        self.assertEqual(self.client.post(url, json={"expected_revision": 99, "note": "review"}).status_code, 409)
        with workspace_store.transaction() as db:
            auditor_room.prepare(db)
            self.assertEqual(db.execute("SELECT count(*) FROM auditor_room_access").fetchone()[0], 0)
        published = self.publish(draft)
        self.assertEqual(self.client.post(url, json={"expected_revision": 2, "note": "again"}).status_code, 409)
        self.user = {"username": "alice", "role": "analyst"}
        self.assertEqual(self.client.post(f"/auditor-room/{draft['id']}/revoke", json={"expected_revision": 2, "note": "withdraw"}).status_code, 403)
        self.assertEqual(self.view(published).status_code, 200)

    def test_bounds_exact_quote_and_manual_literal_validation(self):
        base = {"document_id": "doc", "quote": self.quote, "redactions": []}
        for items in ([], [base] * 9, [{**base, "quote": "not in source"}], [{**base, "redactions": [".*"]}], [{**base, "redactions": [""]}], [{**base, "quote": "x" * 20001}]):
            self.assertEqual(self.client.post("/auditor-room", json={"items": items}).status_code, 422)
        self.quote = "x" * 12000
        self.path.write_text(self.quote, encoding="utf-8")
        self.assertEqual(self.client.post("/auditor-room", json={"items": [{**base, "quote": self.quote}] * 2}).status_code, 422)
        draft = self.draft(redactions=[])
        self.user = {"username": "reviewer", "role": "reviewer"}
        for extra in ({"expires_in_hours": 169}, {"max_views": 1001}, {"note": " "}):
            body = {"expected_revision": 1, "note": "review", **extra}
            self.assertEqual(self.client.post(f"/auditor-room/{draft['id']}/publish", json=body).status_code, 422)

    def test_overlapping_and_repeated_literal_matches_are_fully_masked(self):
        self.quote = "aaaa abc [.* REDACTED"
        self.path.write_text(self.quote, encoding="utf-8")
        draft = self.draft(redactions=["aaa", "ab", "bc", "[.*", "REDACTED"])
        self.assertEqual(draft["data"]["items"][0]["redacted_text"],
                         "[REDACTED] [REDACTED] [REDACTED] [REDACTED]")

    @unittest.skipIf(
        settings.rate_limit_backend == "redis",
        "SQLite rate-limit events are not used by the Redis backend",
    )
    def test_shared_ip_and_room_throttling(self):
        published = self.publish()
        ip_bucket = hashlib.sha256(b"testclient").hexdigest()
        room_bucket = hashlib.sha256(published["record"]["id"].encode()).hexdigest()
        workflow_limiter.reserve([(ip_bucket, "auditor_public_ip", 60)])
        with workspace_store.transaction() as db:
            db.execute("UPDATE rate_limit_events SET at=at+1")
        # Mock only the return of the shared limiter to check denial headers without 60 calls.
        with patch.object(workflow_limiter, "reserve", return_value=(42, [])) as reserve:
            response = self.view(published)
            self.assertEqual(response.status_code, 429)
            self.assertEqual(response.headers["Retry-After"], "42")
            self.assertEqual(response.headers["Cache-Control"], "no-store")
            self.assertEqual(reserve.call_args.args[0], [(ip_bucket, "auditor_public_ip", 60), (room_bucket, "auditor_public_room", 120)])


if __name__ == "__main__":
    unittest.main()
