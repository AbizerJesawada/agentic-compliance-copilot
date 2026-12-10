"""Contract tests for the S3-compatible object store (MinIO)."""

import os
import time
import unittest
from uuid import uuid4

from app.services.object_store import S3ObjectStore


ENDPOINT = os.environ.get("COMPLIANCE_TEST_S3_ENDPOINT", "")
ACCESS_KEY = os.environ.get("COMPLIANCE_TEST_S3_ACCESS_KEY", "")
SECRET_KEY = os.environ.get("COMPLIANCE_TEST_S3_SECRET_KEY", "")
BUCKET = os.environ.get("COMPLIANCE_TEST_S3_BUCKET", "compliance-test")


def _available() -> bool:
    if not (ENDPOINT and ACCESS_KEY and SECRET_KEY):
        return False
    try:
        import boto3  # noqa: F401
    except ImportError:
        return False
    return True


@unittest.skipUnless(_available(), "set COMPLIANCE_TEST_S3_* and install requirements-scaling")
class S3ObjectStoreTests(unittest.TestCase):
    def setUp(self):
        self.store = S3ObjectStore(ENDPOINT, ACCESS_KEY, SECRET_KEY, BUCKET)
        deadline = time.time() + 60
        while True:
            try:
                self.store.ensure_bucket()
                break
            except Exception:
                if time.time() > deadline:
                    raise
                time.sleep(1)
        self.prefix = f"test/{uuid4().hex}/"

    def key(self, name: str) -> str:
        return self.prefix + name

    def test_put_get_exists_delete(self):
        key = self.key("policy.txt")
        self.store.put(key, b"vendor breach policy", content_type="text/plain")
        self.assertTrue(self.store.exists(key))
        self.assertEqual(self.store.get(key), b"vendor breach policy")
        self.store.delete(key)
        self.assertFalse(self.store.exists(key))

    def test_overwrite_replaces_content(self):
        key = self.key("policy.txt")
        self.store.put(key, b"first")
        self.store.put(key, b"second")
        self.assertEqual(self.store.get(key), b"second")

    def test_missing_key(self):
        key = self.key("missing.txt")
        self.assertFalse(self.store.exists(key))
        with self.assertRaises(Exception):
            self.store.get(key)
        self.store.delete(key)


if __name__ == "__main__":
    unittest.main()
