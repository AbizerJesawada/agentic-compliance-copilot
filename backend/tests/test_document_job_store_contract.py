"""Contract tests for document-job leases and operation locks."""

import os
import threading
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from app.core import workspace_store
from app.services import document_jobs
from app.services.document_job_store import PostgresDocumentJobStore, SQLiteDocumentJobStore
from app.services.document_jobs import DocumentJobBusy, StaleDocumentJob


POSTGRES_URL = os.environ.get("COMPLIANCE_TEST_POSTGRES_URL", "")
SCHEMA_PATH = Path(__file__).resolve().parents[2] / "deploy" / "scaling" / "postgres" / "core.sql"


class DocumentJobStoreContract:
    store = None

    def make_store(self):
        raise NotImplementedError

    def reset(self):
        raise NotImplementedError

    def setUp(self):
        self.store = self.make_store()
        self.reset()

    def test_create_claim_checkpoint_finish(self):
        job = self.store.create_job("alice", "upload", {"path": "synthetic.txt"})
        self.assertEqual(job["status"], "queued")
        self.assertEqual(self.store.pending_jobs(), [job["id"]])

        claimed = self.store.claim_job(job["id"])
        self.assertEqual(claimed["status"], "running")
        self.assertEqual(claimed["attempts"], 1)
        self.assertIsNone(self.store.claim_job(job["id"]))

        self.store.checkpoint(job["id"], "indexing", expected_attempt=1)
        self.assertEqual(self.store.get_job(job["id"])["stage"], "indexing")
        with self.assertRaises(StaleDocumentJob):
            self.store.checkpoint(job["id"], "late", expected_attempt=0)

        self.assertTrue(self.store.finish_job(job["id"], {"ok": True}, expected_attempt=1))
        completed = self.store.get_job(job["id"])
        self.assertEqual(completed["status"], "completed")
        self.assertEqual(completed["result"], {"ok": True})

    def test_failure_and_explicit_retry(self):
        job = self.store.create_job("alice", "upload", {"path": "synthetic.txt"})
        self.store.claim_job(job["id"])
        self.assertTrue(self.store.fail_job(job["id"], "parser failed", expected_attempt=1))
        self.assertEqual(self.store.get_job(job["id"])["status"], "failed")
        self.assertIsNone(self.store.claim_job(job["id"]))
        retried = self.store.claim_job(job["id"], retry_failed=True)
        self.assertEqual(retried["status"], "running")
        self.assertEqual(retried["attempts"], 2)

    def test_owner_and_admin_listing(self):
        job = self.store.create_job("alice", "upload", {"path": "synthetic.txt"})
        self.assertEqual([item["id"] for item in self.store.list_jobs("alice")], [job["id"]])
        self.assertEqual(self.store.list_jobs("bob"), [])
        self.assertEqual([item["id"] for item in self.store.list_jobs("admin", admin=True)], [job["id"]])

    def test_operation_lock_is_exclusive(self):
        job = self.store.create_job("alice", "upload", {"path": "synthetic.txt"})
        errors: list[BaseException] = []
        started = threading.Event()
        finished = threading.Event()

        def contender():
            started.set()
            try:
                with self.store.operation_lock(job["id"]):
                    pass
            except BaseException as error:
                errors.append(error)
            finally:
                finished.set()

        with self.store.operation_lock(job["id"]):
            thread = threading.Thread(target=contender)
            thread.start()
            started.wait(timeout=5)
            finished.wait(timeout=5)
            thread.join(timeout=5)
        self.assertEqual(len(errors), 1)
        self.assertIsInstance(errors[0], DocumentJobBusy)

    def test_missing_job(self):
        self.assertIsNone(self.store.get_job("missing"))


class SQLiteDocumentJobStoreTests(DocumentJobStoreContract, unittest.TestCase):
    def make_store(self):
        self.directory = Path(self.enterContext(TemporaryDirectory()))
        self.enterContext(
            patch.object(workspace_store, "DATABASE_PATH", self.directory / "state.sqlite3")
        )
        workspace_store.initialize_database()
        return SQLiteDocumentJobStore()

    def reset(self):
        with workspace_store.transaction() as db:
            document_jobs.ensure_jobs(db)
            db.execute("DELETE FROM document_jobs")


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
class PostgresDocumentJobStoreTests(DocumentJobStoreContract, unittest.TestCase):
    def make_store(self):
        import psycopg

        with psycopg.connect(POSTGRES_URL) as connection:
            connection.execute(SCHEMA_PATH.read_text(encoding="utf-8"))
        return PostgresDocumentJobStore(POSTGRES_URL)

    def reset(self):
        import psycopg

        with psycopg.connect(POSTGRES_URL) as connection:
            connection.execute("TRUNCATE document_jobs")


if __name__ == "__main__":
    unittest.main()
