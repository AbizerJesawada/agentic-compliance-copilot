"""Fencing and physical-write isolation for durable document operations."""
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from app.core import workspace_store
from app.services import document_jobs as jobs


class DocumentJobLeaseTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.enterContext(patch.object(workspace_store, "DATABASE_PATH", self.root / "state.sqlite3"))

    def expire(self, identifier):
        with workspace_store.transaction() as db:
            db.execute("UPDATE document_jobs SET lease_until='2000-01-01' WHERE id=?", (identifier,))

    def test_stale_claim_cannot_checkpoint_finish_or_fail_new_claim(self):
        identifier = jobs.create_job("alice", "upload", {})["id"]
        first = jobs.claim_job(identifier)
        self.expire(identifier)
        second = jobs.claim_job(identifier)
        self.assertEqual(second["attempts"], first["attempts"] + 1)
        with self.assertRaises(jobs.StaleDocumentJob):
            jobs.checkpoint(identifier, "stale", expected_attempt=first["attempts"])
        self.assertFalse(jobs.finish_job(identifier, {"wrong": True}, expected_attempt=first["attempts"]))
        self.assertFalse(jobs.fail_job(identifier, "wrong", expected_attempt=first["attempts"]))
        self.assertEqual(jobs.get_job(identifier)["status"], "running")
        jobs.checkpoint(identifier, "indexing", expected_attempt=second["attempts"])
        self.assertTrue(jobs.finish_job(identifier, {"ok": True}, expected_attempt=second["attempts"]))
        self.assertFalse(jobs.fail_job(identifier, "late", expected_attempt=second["attempts"]))
        self.assertEqual(jobs.get_job(identifier)["result"], {"ok": True})

    def test_exhausted_expired_job_is_failed_and_explicit_retry_is_possible(self):
        identifier = jobs.create_job("alice", "upload", {})["id"]
        for _ in range(jobs.MAX_ATTEMPTS):
            self.assertIsNotNone(jobs.claim_job(identifier))
            self.expire(identifier)
        self.assertNotIn(identifier, jobs.pending_jobs())
        failed = jobs.get_job(identifier)
        self.assertEqual(failed["status"], "failed")
        self.assertIn("exhausted", failed["error"])
        self.assertIsNone(jobs.claim_job(identifier))
        self.assertEqual(jobs.claim_job(identifier, retry_failed=True)["attempts"], jobs.MAX_ATTEMPTS + 1)

    def test_physical_lock_survives_lease_expiry_and_releases_after_error(self):
        identifier = jobs.create_job("alice", "upload", {})["id"]
        other = jobs.create_job("alice", "upload", {})["id"]
        with self.assertRaisesRegex(RuntimeError, "processing failed"):
            with jobs.operation_lock(identifier):
                jobs.claim_job(identifier)
                self.expire(identifier)
                with self.assertRaises(jobs.DocumentJobBusy):
                    with jobs.operation_lock(identifier):
                        self.fail("A second physical writer must never enter")
                with jobs.operation_lock(other):
                    pass
                raise RuntimeError("processing failed")
        with jobs.operation_lock(identifier):
            self.assertIsNotNone(jobs.claim_job(identifier))

    def test_physical_lock_rejects_path_traversal(self):
        with self.assertRaises(ValueError):
            with jobs.operation_lock("../escape"):
                self.fail("Invalid job identifier entered lock")
        self.assertFalse((self.root / "job_locks").exists())
