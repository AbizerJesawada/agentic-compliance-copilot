"""Contract tests for the Postgres durable task queue."""

import os
import threading
import unittest
from pathlib import Path

from app.services.task_queue import PostgresTaskQueue


POSTGRES_URL = os.environ.get("COMPLIANCE_TEST_POSTGRES_URL", "")
SCHEMA_PATH = Path(__file__).resolve().parents[2] / "deploy" / "scaling" / "postgres" / "core.sql"


def _available() -> bool:
    if not POSTGRES_URL:
        return False
    try:
        import psycopg

        with psycopg.connect(POSTGRES_URL) as connection:
            connection.execute("SELECT 1")
    except Exception:
        return False
    return True


@unittest.skipUnless(_available(), "set COMPLIANCE_TEST_POSTGRES_URL and install requirements-scaling")
class PostgresTaskQueueTests(unittest.TestCase):
    def setUp(self):
        import psycopg

        with psycopg.connect(POSTGRES_URL) as connection:
            connection.execute(SCHEMA_PATH.read_text(encoding="utf-8"))
            connection.execute("TRUNCATE worker_tasks")
        self.queue = PostgresTaskQueue(POSTGRES_URL, max_attempts=2)

    def test_enqueue_claim_ack(self):
        task = self.queue.enqueue("documents", {"path": "synthetic.txt"})
        self.assertEqual(task["status"], "queued")
        claimed = self.queue.claim("documents")
        self.assertEqual(claimed["id"], task["id"])
        self.assertEqual(claimed["attempts"], 1)
        self.assertEqual(claimed["payload"], {"path": "synthetic.txt"})
        self.assertEqual(self.queue.claim("documents"), None)
        self.assertTrue(self.queue.ack(task["id"]))
        self.assertFalse(self.queue.ack(task["id"]))
        self.assertIsNone(self.queue.get(task["id"]))

    def test_nack_delay_and_extend(self):
        task = self.queue.enqueue("documents", {"n": 1})
        self.assertIsNotNone(self.queue.claim("documents"))
        self.assertTrue(self.queue.extend(task["id"], seconds=30))
        self.assertTrue(self.queue.nack(task["id"], delay_seconds=30, error="retry later"))
        self.assertIsNone(self.queue.claim("documents"))
        row = self.queue.get(task["id"])
        self.assertEqual(row["status"], "queued")
        self.assertEqual(row["last_error"], "retry later")

    def test_max_attempts_fails_the_task(self):
        task = self.queue.enqueue("documents", {"n": 1})
        self.assertIsNotNone(self.queue.claim("documents"))
        self.assertTrue(self.queue.nack(task["id"]))
        self.assertIsNotNone(self.queue.claim("documents"))
        self.assertFalse(self.queue.nack(task["id"]))
        self.assertEqual(self.queue.get(task["id"])["status"], "failed")
        self.assertIsNone(self.queue.claim("documents"))

    def test_queue_isolation(self):
        documents = self.queue.enqueue("documents", {"kind": "doc"})
        monitoring = self.queue.enqueue("monitor", {"kind": "monitor"})
        claimed = self.queue.claim("monitor")
        self.assertEqual(claimed["id"], monitoring["id"])
        self.assertEqual(self.queue.get(documents["id"])["status"], "queued")

    def test_concurrent_claims_are_unique(self):
        tasks = [self.queue.enqueue("documents", {"n": index}) for index in range(20)]
        claimed = []
        lock = threading.Lock()

        def worker():
            while True:
                task = self.queue.claim("documents")
                if task is None:
                    return
                with lock:
                    claimed.append(task["id"])

        threads = [threading.Thread(target=worker) for _ in range(8)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=15)
        self.assertEqual(sorted(claimed), sorted(task["id"] for task in tasks))
        self.assertEqual(len(claimed), len(set(claimed)))


if __name__ == "__main__":
    unittest.main()
