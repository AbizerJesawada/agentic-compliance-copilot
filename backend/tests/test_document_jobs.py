import json
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from fastapi.testclient import TestClient
from app.main import app
from app.core import workspace_store
from app.api import documents
from app.services import auth, audit_trail, document_jobs, document_registry


class DocumentJobTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        for module, attr, value in (
            (workspace_store, "DATABASE_PATH", self.root / "state.sqlite3"),
            (auth, "USERS_FILE", self.root / "users.json"),
            (audit_trail, "AUDIT_FILE", self.root / "audit.json"),
            (document_registry, "REGISTRY_FILE", self.root / "registry.json"),
            (documents, "UPLOAD_DIR", self.root / "uploads"),
            (documents, "EXTRACTED_TEXT_DIR", self.root / "text"),
            (documents, "CHUNKS_DIR", self.root / "chunks"),
        ):
            self.enterContext(patch.object(module, attr, value))
        auth.save_users([{"username": name, "role": role, "password_hash": auth.hash_password("a-long-test-password")}
                         for name, role in (("alice", "analyst"), ("bob", "analyst"), ("root", "admin"))])
        self.client = self.enterContext(TestClient(app))
        self.headers = {"Authorization": "Bearer " + auth.create_token("alice", "analyst")}
        self.other = {"Authorization": "Bearer " + auth.create_token("bob", "analyst")}
        self.index = self.enterContext(patch.object(documents, "index_chunks_file", return_value={"indexed_count": 1}))
        self.enterContext(patch.object(documents, "remove_document_chunks"))
        self.enterContext(patch.object(documents, "invalidate_document_index"))

    def upload(self, deferred=False):
        return self.client.post("/documents/upload" + ("?defer_processing=true" if deferred else ""),
                                headers=self.headers, files={"file": ("policy.txt", b"Records must be encrypted.", "text/plain")})

    def test_csv_cells_survive_sync_queued_and_recovered_indexing(self):
        from app.document_worker import run_once
        from app.services import vector_store

        raw = b'vendor|id,note,empty\r\n"A, Inc","one | two\r\nthree",\r\n,,\r\n'
        expected = ["CSV row: 1\nvendor|id: A, Inc\nnote: one | two\r\nthree\nempty: ",
                    "CSV row: 2\nvendor|id: \nnote: \nempty: "]
        self.enterContext(patch.object(vector_store, "CHROMA_DIR", self.root / "index"))
        collection = self.enterContext(patch.object(vector_store, "get_collection")).return_value
        collection.get.return_value = {"ids": []}
        self.index.side_effect = vector_store.index_chunks_file
        for mode in ("sync", "queued", "retry-index"):
            with self.subTest(mode=mode):
                collection.upsert.side_effect = RuntimeError("index offline") if mode == "retry-index" else None
                response = self.client.post("/documents/upload", headers=self.headers,
                    params={"defer_processing": mode == "queued"},
                    files={"file": (f"{mode}.csv", raw, "text/csv")})
                self.assertEqual(response.status_code, 202 if mode == "queued" else 200, response.text)
                result = response.json()
                if mode == "queued":
                    self.assertEqual(run_once(), 1)
                    result = document_jobs.get_job(result["job"]["id"])["result"]
                elif mode == "retry-index":
                    self.assertTrue(result["index_error"])
                    collection.upsert.side_effect = None
                    retry = self.client.post(f"/documents/{result['document_id']}/retry-index", headers=self.headers)
                    self.assertEqual(retry.status_code, 200, retry.text)
                source = Path(result["extracted_text_path"])
                self.assertEqual(source.read_bytes(), raw)
                self.assertEqual(collection.upsert.call_args.kwargs["documents"], expected)
                with vector_store._lexical_db() as db:
                    stored = db.execute("SELECT text FROM chunk_fts WHERE source=? ORDER BY chunk_id",
                                        (vector_store.source_key(source),)).fetchall()
                self.assertEqual([row[0] for row in stored], expected)
                # A previously flattened artifact cannot be decoded; manual
                # re-chunking can still rebuild from the retained original.
                source.write_text("old | artifact", encoding="utf-8")
                manual = self.client.post("/documents/chunk", headers=self.headers,
                                          json={"extracted_text_path": str(source), "chunking_method": "auto"})
                self.assertEqual(manual.status_code, 200, manual.text)
                records = json.loads(Path(manual.json()["chunks_path"]).read_text(encoding="utf-8"))
                self.assertEqual([record["text"] for record in records], expected)

    def test_deferred_job_persists_then_worker_completes(self):
        response = self.upload(True)
        self.assertEqual(response.status_code, 202, response.text)
        identifier = response.json()["job"]["id"]
        self.index.assert_not_called()
        self.assertEqual(document_jobs.get_job(identifier)["status"], "queued")
        from app.document_worker import run_once
        self.assertEqual(run_once(), 1)
        completed = self.client.get(f"/documents/jobs/{identifier}", headers=self.headers).json()
        self.assertEqual(completed["status"], "completed")
        self.assertEqual(completed["result"]["version"], 1)
        self.assertEqual(documents.execute_document_job(identifier)["document_id"], completed["result"]["document_id"])
        self.assertEqual(len(document_registry.list_documents()), 1)

    def test_failed_extraction_retains_raw_and_owner_can_retry(self):
        response = self.upload(True)
        identifier = response.json()["job"]["id"]
        with patch.object(documents, "extract_text_from_file", side_effect=RuntimeError("temporary parser outage")):
            with self.assertRaises(Exception):
                documents.execute_document_job(identifier)
        job = document_jobs.get_job(identifier)
        self.assertEqual(job["status"], "failed")
        self.assertTrue(Path(job["payload"]["file_path"]).is_file())
        denied = self.client.post(f"/documents/jobs/{identifier}/retry", headers=self.other)
        self.assertEqual(denied.status_code, 404)
        retried = self.client.post(f"/documents/jobs/{identifier}/retry", headers=self.headers)
        self.assertEqual(retried.status_code, 200, retried.text)
        self.assertEqual(document_jobs.get_job(identifier)["status"], "completed")

    def test_partial_delete_is_hidden_and_retry_is_idempotent(self):
        uploaded = self.upload().json()
        identifier = uploaded["document_id"]
        with patch.object(documents, "remove_document_chunks", side_effect=RuntimeError("index unavailable")):
            with self.assertRaises(RuntimeError):
                documents.delete_document_and_indexes(identifier, {"username": "alice", "role": "analyst"})
        self.assertEqual(document_registry.get_document(identifier)["status"], "deleting")
        jobs = document_jobs.list_jobs("alice")
        deletion = next(job for job in jobs if job["kind"] == "delete")
        response = self.client.post(f"/documents/jobs/{deletion['id']}/retry", headers=self.headers)
        self.assertEqual(response.status_code, 200, response.text)
        self.assertIsNone(document_registry.get_document(identifier))
        self.assertFalse(Path(uploaded["path"]).exists())
        self.assertEqual(documents.execute_document_job(deletion["id"])["document_id"], identifier)

    def test_claim_is_exclusive_and_expired_lease_recovers(self):
        job = document_jobs.create_job("alice", "upload", {})
        first = document_jobs.claim_job(job["id"])
        self.assertIsNotNone(first)
        self.assertIsNone(document_jobs.claim_job(job["id"]))
        with workspace_store.transaction() as db:
            db.execute("UPDATE document_jobs SET lease_until='2000-01-01' WHERE id=?", (job["id"],))
        self.assertIn(job["id"], document_jobs.pending_jobs())
        self.assertEqual(document_jobs.claim_job(job["id"])["attempts"], 2)

    def test_replay_after_registry_commit_does_not_duplicate_version(self):
        queued = self.upload(True).json()["job"]["id"]
        with patch.object(document_jobs, "finish_job", side_effect=RuntimeError("crash before acknowledgement")):
            with self.assertRaisesRegex(RuntimeError, "acknowledgement"):
                documents.execute_document_job(queued)
        original = document_registry.list_documents()[0]
        result = documents.execute_document_job(queued, retry_failed=True)
        self.assertEqual(result["document_id"], original["id"])
        self.assertEqual(result["version"], 1)
        self.assertEqual(len(document_registry.list_documents()), 1)

    def test_manual_index_requires_owner_and_failed_replace_is_not_searchable(self):
        uploaded = self.upload().json()
        body = {"chunks_path": uploaded["chunks_path"]}
        denied = self.client.post("/documents/index", headers=self.other, json=body)
        self.assertEqual(denied.status_code, 403)
        self.index.side_effect = RuntimeError("index offline")
        with self.assertRaises(RuntimeError):
            self.client.post("/documents/index", headers=self.headers, json=body)
        self.assertEqual(document_registry.get_document(uploaded["document_id"])["status"], "uploaded")
        self.index.side_effect = None
        restored = self.client.post("/documents/index", headers=self.headers, json=body)
        self.assertEqual(restored.status_code, 200, restored.text)
        self.assertEqual(document_registry.get_document(uploaded["document_id"])["status"], "indexed")

    def test_job_listing_is_owner_scoped(self):
        self.upload(True)
        response = self.client.get("/documents/jobs", headers=self.other)
        self.assertEqual(response.json(), {"jobs": []})


if __name__ == "__main__":
    unittest.main()
