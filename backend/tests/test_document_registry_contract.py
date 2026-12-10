"""Contract tests for the document registry adapters."""

import os
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from app.core import workspace_store
from app.services import audit_trail, document_registry
from app.services.document_registry_store import PostgresDocumentRegistry, SQLiteDocumentRegistry


POSTGRES_URL = os.environ.get("COMPLIANCE_TEST_POSTGRES_URL", "")
SCHEMA_PATH = Path(__file__).resolve().parents[2] / "deploy" / "scaling" / "postgres" / "core.sql"


class DocumentRegistryContract:
    store = None

    def make_store(self):
        raise NotImplementedError

    def reset(self):
        raise NotImplementedError

    def audit_entries(self) -> list[dict]:
        raise NotImplementedError

    def setUp(self):
        self.store = self.make_store()
        self.reset()

    def register(self, name: str, saved: str, *, chunks: bool = True, owner: str = "alice"):
        return self.store.register_document(
            name, saved,
            Path("/synthetic") / saved,
            Path("/synthetic") / f"{Path(saved).stem}.txt",
            Path("/synthetic") / f"{Path(saved).stem}.json" if chunks else None,
            10, 100, owner,
        )

    def test_versions_supersede_previous(self):
        first = self.register("policy.txt", "saved-1.txt")
        second = self.register("policy.txt", "saved-2.txt")
        first_after = self.store.get_document(first["id"])
        self.assertEqual(second["version"], 2)
        self.assertEqual(first_after["status"], "superseded")
        self.assertEqual(first_after["superseded_by"], second["id"])

    def test_saved_filename_is_idempotent(self):
        first = self.register("policy.txt", "saved-1.txt")
        repeat = self.register("policy.txt", "saved-1.txt")
        self.assertEqual(repeat["id"], first["id"])
        self.assertEqual(len(self.store.load_registry()), 1)

    def test_retrieval_filters_current_and_history(self):
        first = self.register("policy.txt", "saved-1.txt")
        second = self.register("policy.txt", "saved-2.txt")
        current = self.store.retrieval_documents()
        history = self.store.retrieval_documents(include_history=True)
        self.assertEqual([item["id"] for item in current], [second["id"]])
        self.assertEqual({item["id"] for item in history}, {first["id"], second["id"]})

    def test_delete_latest_promotes_predecessor(self):
        first = self.register("policy.txt", "saved-1.txt")
        second = self.register("policy.txt", "saved-2.txt")
        self.assertTrue(self.store.delete_document(second["id"]))
        promoted = self.store.get_document(first["id"])
        self.assertEqual(promoted["status"], "indexed")
        self.assertIsNone(promoted["superseded_by"])
        self.assertEqual([item["id"] for item in self.store.retrieval_documents()], [first["id"]])

    def test_delete_oldest_links_successor(self):
        first = self.register("policy.txt", "saved-1.txt")
        second = self.register("policy.txt", "saved-2.txt")
        self.assertTrue(self.store.delete_document(first["id"]))
        self.assertIsNone(self.store.get_document(first["id"]))
        self.assertEqual(self.store.get_document(second["id"])["version"], 2)

    def test_missing_delete_returns_false(self):
        self.assertFalse(self.store.delete_document("missing"))

    def test_record_index_recovery_updates_and_audits(self):
        document = self.register("policy.txt", "saved-1.txt", chunks=False)
        self.assertEqual(document["status"], "uploaded")
        self.assertTrue(self.store.record_index_recovery(
            document["id"], Path("/synthetic/saved-1.json"), "alice", 3,
        ))
        recovered = self.store.get_document(document["id"])
        self.assertEqual(recovered["status"], "indexed")
        self.assertEqual(recovered["chunks_path"], str(Path("/synthetic/saved-1.json")))
        self.assertFalse(self.store.record_index_recovery(
            document["id"], Path("/synthetic/saved-1.json"), "alice", 3,
        ))
        entries = self.audit_entries()
        self.assertEqual(len(entries), 1)
        self.assertEqual(entries[0]["action"], "document.index_recovered")
        self.assertEqual(entries[0]["details"]["indexed_count"], 3)


class SQLiteDocumentRegistryTests(DocumentRegistryContract, unittest.TestCase):
    def make_store(self):
        self.directory = Path(self.enterContext(TemporaryDirectory()))
        self.enterContext(
            patch.object(workspace_store, "DATABASE_PATH", self.directory / "state.sqlite3")
        )
        self.enterContext(
            patch.object(document_registry, "REGISTRY_FILE", self.directory / "documents.json")
        )
        self.enterContext(patch.object(audit_trail, "AUDIT_FILE", self.directory / "audit.json"))
        workspace_store.initialize_database()
        return SQLiteDocumentRegistry()

    def reset(self):
        with workspace_store.transaction() as db:
            document_registry._ensure(db)
            audit_trail.prepare_audit(db)
            db.execute("DELETE FROM documents")
            db.execute("DELETE FROM audit_events")

    def audit_entries(self):
        return audit_trail.list_audit_entries(100)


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
class PostgresDocumentRegistryTests(DocumentRegistryContract, unittest.TestCase):
    def make_store(self):
        import psycopg

        with psycopg.connect(POSTGRES_URL) as connection:
            connection.execute(SCHEMA_PATH.read_text(encoding="utf-8"))
        return PostgresDocumentRegistry(POSTGRES_URL)

    def reset(self):
        import psycopg

        with psycopg.connect(POSTGRES_URL) as connection:
            connection.execute("TRUNCATE documents, audit_events RESTART IDENTITY")

    def audit_entries(self):
        import psycopg
        from psycopg.rows import dict_row

        with psycopg.connect(POSTGRES_URL, row_factory=dict_row) as connection:
            return connection.execute(
                "SELECT action, details FROM audit_events ORDER BY sequence"
            ).fetchall()


if __name__ == "__main__":
    unittest.main()
