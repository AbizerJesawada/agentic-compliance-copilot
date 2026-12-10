"""Contract tests for copying document files to object storage."""

import hashlib
import json
import os
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import uuid4

from app.services.file_migration import (
    MANIFEST_KEY,
    load_manifest,
    migrate_document_files,
    read_chunks,
    read_extracted_text,
    read_file,
)
from app.services.object_store import S3ObjectStore


ENDPOINT = os.environ.get("COMPLIANCE_TEST_S3_ENDPOINT", "")
ACCESS_KEY = os.environ.get("COMPLIANCE_TEST_S3_ACCESS_KEY", "")
SECRET_KEY = os.environ.get("COMPLIANCE_TEST_S3_SECRET_KEY", "")


def _available() -> bool:
    if not (ENDPOINT and ACCESS_KEY and SECRET_KEY):
        return False
    try:
        import boto3  # noqa: F401
    except ImportError:
        return False
    return True


@unittest.skipUnless(_available(), "set COMPLIANCE_TEST_S3_* and install requirements-scaling")
class FileMigrationTests(unittest.TestCase):
    def setUp(self):
        self.directory = Path(self.enterContext(TemporaryDirectory()))
        self.store = S3ObjectStore(
            ENDPOINT, ACCESS_KEY, SECRET_KEY, f"compliance-files-{uuid4().hex}",
        )
        self.store.ensure_bucket()
        self.source = self.directory / "policy.txt"
        self.source.write_bytes(b"vendor breach policy")
        self.extracted = self.directory / "policy.extracted.txt"
        self.extracted.write_text("Vendor breach policy.", encoding="utf-8")
        self.chunks = self.directory / "policy.chunks.json"
        self.chunks.write_text('[{"text": "Vendor breach policy."}]', encoding="utf-8")
        self.document = {
            "id": str(uuid4()),
            "file_path": str(self.source),
            "extracted_text_path": str(self.extracted),
            "chunks_path": str(self.chunks),
        }

    def test_copies_and_verifies_every_file(self):
        report = migrate_document_files([self.document], self.store)
        self.assertEqual(report["total_files"], 3)
        self.assertEqual(report["total_bytes"],
                         self.source.stat().st_size + self.extracted.stat().st_size
                         + self.chunks.stat().st_size)
        self.assertFalse(report["registry_paths_rewritten"])
        self.assertEqual(report["missing"], [])
        by_role = {item["role"]: item for item in report["files"]}
        self.assertEqual(set(by_role), {"source", "extracted", "chunks"})
        self.assertEqual(by_role["source"]["content_type"], "text/plain")
        self.assertEqual(by_role["extracted"]["content_type"], "text/plain; charset=utf-8")
        self.assertEqual(by_role["chunks"]["content_type"], "application/json")
        for role, path in (
            ("source", self.source), ("extracted", self.extracted), ("chunks", self.chunks),
        ):
            item = by_role[role]
            self.assertEqual(self.store.get(item["object_key"]), path.read_bytes())
            self.assertEqual(item["sha256"], hashlib.sha256(path.read_bytes()).hexdigest())
            self.assertNotIn(str(self.directory), item["object_key"])
            self.assertNotIn(str(path), item["object_key"])

    def test_second_run_is_idempotent(self):
        first = migrate_document_files([self.document], self.store)
        second = migrate_document_files([self.document], self.store)
        self.assertEqual(first, second)

    def test_manifest_and_read_path(self):
        report = migrate_document_files([self.document], self.store)
        self.assertEqual(report["manifest_key"], MANIFEST_KEY)
        manifest = load_manifest(self.store)
        self.assertEqual(len(manifest["files"]), 3)
        self.assertNotIn(str(self.directory), json.dumps(manifest))
        self.assertEqual(
            read_file(self.store, self.document["id"], "source", manifest=manifest),
            self.source.read_bytes(),
        )
        self.assertEqual(
            read_extracted_text(self.store, self.document["id"], manifest=manifest),
            "Vendor breach policy.",
        )
        self.assertEqual(
            read_chunks(self.store, self.document["id"], manifest=manifest),
            [{"text": "Vendor breach policy."}],
        )
        with self.assertRaises(KeyError):
            read_file(self.store, self.document["id"], "missing", manifest=manifest)

    def test_store_document_files_merges_manifest(self):
        from app.services.file_migration import store_document_files

        first = store_document_files(self.store, self.document)
        other = dict(self.document)
        other["id"] = str(uuid4())
        second = store_document_files(self.store, other)
        self.assertEqual(len(first["files"]), 3)
        self.assertEqual(len(second["files"]), 3)
        manifest = load_manifest(self.store)
        self.assertEqual(len(manifest["files"]), 6)
        self.assertEqual(
            len([item for item in manifest["files"] if item["document_id"] == self.document["id"]]),
            3,
        )

    def test_missing_file_can_be_strict_or_reported(self):
        missing = dict(self.document)
        missing["id"] = str(uuid4())
        missing["chunks_path"] = str(self.directory / "missing.json")
        with self.assertRaises(FileNotFoundError):
            migrate_document_files([missing], self.store)
        report = migrate_document_files([missing], self.store, strict=False)
        self.assertEqual(report["total_files"], 2)
        self.assertEqual(len(report["missing"]), 1)
        self.assertEqual(report["missing"][0]["role"], "chunks")

    def test_document_id_must_be_a_uuid(self):
        with self.assertRaises(ValueError):
            migrate_document_files([{**self.document, "id": "../escape"}], self.store)


if __name__ == "__main__":
    unittest.main()
