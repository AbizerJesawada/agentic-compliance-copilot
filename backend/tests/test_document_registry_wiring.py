"""Postgres wiring for the document registry service functions."""

import os
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import patch
from uuid import uuid4

from app.services import document_registry


POSTGRES_URL = os.environ.get("COMPLIANCE_TEST_POSTGRES_URL", "")
SCHEMA_PATH = Path(__file__).resolve().parents[2] / "deploy" / "scaling" / "postgres" / "core.sql"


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
class DocumentRegistryWiringTests(unittest.TestCase):
    def setUp(self):
        self.directory = Path(self.enterContext(TemporaryDirectory()))
        self.source = self.directory / "policy.txt"
        self.source.write_text("Vendor breach policy.", encoding="utf-8")
        self.chunks = self.directory / "policy_chunks.json"
        self.chunks.write_text("[]", encoding="utf-8")
        import psycopg

        with psycopg.connect(POSTGRES_URL) as connection:
            connection.execute(SCHEMA_PATH.read_text(encoding="utf-8"))
            connection.execute("TRUNCATE documents RESTART IDENTITY")
        self.settings = SimpleNamespace(
            storage_backend="postgres", postgres_url=POSTGRES_URL,
        )

    def test_registry_functions_use_postgres(self):
        with patch.object(document_registry, "settings", self.settings):
            first = document_registry.register_document(
                "policy.txt", f"saved-{uuid4().hex}.txt", self.source, self.source,
                self.chunks, 20, 20, "alice",
            )
            second = document_registry.register_document(
                "policy.txt", f"saved-{uuid4().hex}.txt", self.source, self.source,
                self.chunks, 20, 20, "alice",
            )
            self.assertEqual(first["version"], 1)
            self.assertEqual(second["version"], 2)
            self.assertEqual(
                [item["id"] for item in document_registry.retrieval_documents()],
                [second["id"]],
            )
            self.assertEqual(
                len(document_registry.retrieval_documents(include_history=True)), 2,
            )
            self.assertEqual(document_registry.get_document(first["id"])["status"], "superseded")
            self.assertTrue(document_registry.delete_document(first["id"]))
            self.assertIsNone(document_registry.get_document(first["id"]))
            recovered = document_registry.register_document(
                "new.txt", f"saved-{uuid4().hex}.txt", self.source, self.source,
                None, 20, 20, "alice",
            )
            self.assertEqual(recovered["status"], "uploaded")
            self.assertTrue(document_registry.record_index_recovery(
                recovered["id"], self.chunks, "alice", 1,
            ))
            self.assertEqual(document_registry.get_document(recovered["id"])["status"], "indexed")
        import psycopg

        with psycopg.connect(POSTGRES_URL) as connection:
            self.assertEqual(
                connection.execute("SELECT COUNT(*) FROM documents").fetchone()[0], 2,
            )


if __name__ == "__main__":
    unittest.main()
