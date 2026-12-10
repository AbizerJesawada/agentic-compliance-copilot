"""End-to-end data cutover across Postgres, pgvector and object storage."""

import os
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
from uuid import uuid4

from app.core import workspace_store
from app.services import audit_trail, control_review, document_registry, user_feedback
from app.services.auth_store import SQLiteIdentityStore
from app.services.cutover_data import run_data_cutover
from app.services.document_registry_store import SQLiteDocumentRegistry
from app.services.file_migration import load_manifest
from app.services.object_store import S3ObjectStore
from app.services.postgres_lexical import PostgresLexicalIndex


PGVECTOR_URL = os.environ.get("COMPLIANCE_TEST_PGVECTOR_URL", "")
S3_ENDPOINT = os.environ.get("COMPLIANCE_TEST_S3_ENDPOINT", "")
S3_ACCESS = os.environ.get("COMPLIANCE_TEST_S3_ACCESS_KEY", "")
S3_SECRET = os.environ.get("COMPLIANCE_TEST_S3_SECRET_KEY", "")


def embed(texts):
    vectors = []
    for text in texts:
        vector = [0.0] * 384
        vector[0] = float(len(text))
        vectors.append(vector)
    return vectors


def _available() -> bool:
    if not (PGVECTOR_URL and S3_ENDPOINT and S3_ACCESS and S3_SECRET):
        return False
    try:
        import boto3  # noqa: F401
        import psycopg

        with psycopg.connect(PGVECTOR_URL) as connection:
            connection.execute("SELECT 1")
    except Exception:
        return False
    return True


@unittest.skipUnless(_available(), "set PGVECTOR and S3 test variables and install requirements-scaling")
class DataCutoverTests(unittest.TestCase):
    def setUp(self):
        self.directory = Path(self.enterContext(TemporaryDirectory()))
        self.users_file = self.directory / "users.json"
        self.enterContext(
            patch.object(workspace_store, "DATABASE_PATH", self.directory / "state.sqlite3")
        )
        self.enterContext(
            patch.object(document_registry, "REGISTRY_FILE", self.directory / "documents.json")
        )
        self.enterContext(patch.object(audit_trail, "AUDIT_FILE", self.directory / "audit.json"))
        self.enterContext(
            patch.object(control_review, "REVIEW_QUEUE_FILE", self.directory / "controls.json")
        )
        self.enterContext(
            patch.object(user_feedback, "FEEDBACK_FILE_PATH", self.directory / "feedback.json")
        )
        workspace_store.initialize_database()
        self._seed()

    def _document(self, saved: str, label: str, text: str):
        uploads = self.directory / "uploads"
        uploads.mkdir(exist_ok=True)
        source = uploads / saved
        source.write_text(text, encoding="utf-8")
        extracted = uploads / f"{Path(saved).stem}.extracted.txt"
        extracted.write_text(text, encoding="utf-8")
        chunks = self.directory / "chunks" / f"{Path(saved).stem}_chunks.json"
        chunks.parent.mkdir(exist_ok=True)
        chunks.write_text(
            f'[{{"chunk_index": 0, "text": "{label} content.", '
            f'"source_path": "{extracted.as_posix()}"}}]',
            encoding="utf-8",
        )
        return source, extracted, chunks

    def _seed(self):
        SQLiteIdentityStore(self.users_file).save_users([
            {"username": "alice", "role": "analyst", "password_hash": "a"},
        ])
        registry = SQLiteDocumentRegistry()
        first = self._document("policy-v1.txt", "superseded", "Old policy")
        registry.register_document(
            "policy.txt", "policy-v1.txt", first[0], first[1], first[2], 10, 10, "alice",
        )
        second = self._document("policy-v2.txt", "current", "Current policy")
        registry.register_document(
            "policy.txt", "policy-v2.txt", second[0], second[1], second[2], 14, 14, "alice",
        )

    def test_cutover_populates_all_targets_and_excludes_superseded_search(self):
        documents = SQLiteDocumentRegistry().load_registry()
        self.assertEqual(len(documents), 2)
        store = S3ObjectStore(
            S3_ENDPOINT, S3_ACCESS, S3_SECRET, f"compliance-cutover-{uuid4().hex}",
        )
        store.ensure_bucket()
        report = run_data_cutover(
            postgres_url=PGVECTOR_URL,
            pgvector_url=PGVECTOR_URL,
            object_store=store,
            documents=documents,
            source_database=workspace_store.DATABASE_PATH,
            users_file=self.users_file,
            embed=embed,
        )
        self.assertEqual(report["status"], "data_cutover_ready")
        self.assertTrue(report["application_wiring_required"])
        self.assertEqual(report["files"]["total_files"], 6)
        expected_bytes = sum(
            Path(document[field]).stat().st_size
            for document in documents
            for field in ("file_path", "extracted_text_path", "chunks_path")
            if document.get(field)
        )
        self.assertEqual(report["files"]["total_bytes"], expected_bytes)
        self.assertEqual(len(load_manifest(store)["files"]), 6)
        self.assertEqual(report["search"]["documents"], 1)
        self.assertEqual(report["search"]["chunks"], 1)
        self.assertEqual(report["relational"]["tables"]["documents"]["rows"], 2)

        from app.services.document_registry_store import PostgresDocumentRegistry

        self.assertEqual(len(PostgresDocumentRegistry(PGVECTOR_URL).load_registry()), 2)
        lexical = PostgresLexicalIndex(PGVECTOR_URL)
        self.assertEqual(len(lexical.search("current")), 1)
        self.assertEqual(lexical.search("superseded"), [])


if __name__ == "__main__":
    unittest.main()
