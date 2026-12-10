"""End-to-end rollback drill after the relational migration."""

import base64
import os
import time
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from app.core import workspace_store
from app.services import audit_trail, control_review, document_registry
from app.services.auth_store import SQLiteIdentityStore
from app.services.cutover_rollback import run_rollback_drill
from app.services.document_registry_store import SQLiteDocumentRegistry


POSTGRES_URL = os.environ.get("COMPLIANCE_TEST_POSTGRES_URL", "")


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
class RollbackDrillTests(unittest.TestCase):
    def setUp(self):
        parent = Path(__file__).resolve().parents[2] / ".cutover-test-tmp"
        parent.mkdir(exist_ok=True)
        self.directory = Path(self.enterContext(TemporaryDirectory(dir=parent)))
        self.data = self.directory / "data"
        self.data.mkdir()
        self.users_file = self.data / "users.json"
        self.enterContext(
            patch.object(workspace_store, "DATABASE_PATH", self.data / "state.sqlite3")
        )
        self.enterContext(
            patch.object(document_registry, "REGISTRY_FILE", self.data / "documents.json")
        )
        self.enterContext(patch.object(audit_trail, "AUDIT_FILE", self.data / "audit.json"))
        self.enterContext(
            patch.object(control_review, "REVIEW_QUEUE_FILE", self.data / "controls.json")
        )
        workspace_store.initialize_database()
        self._seed()
        self.key_file = self.directory / "backup.key"
        self.key_file.write_text(
            base64.urlsafe_b64encode(bytes(range(32))).decode("ascii") + "\n",
            encoding="ascii",
        )
        self.work_dir = self.directory / "rollback"

    def _seed(self):
        identity = SQLiteIdentityStore(self.users_file)
        identity.save_users([
            {"username": "alice", "role": "analyst", "password_hash": "a"},
        ])
        identity.create_session("hash-1", "alice", "analyst", time.time() + 3600)
        uploads = self.data / "uploads"
        uploads.mkdir()
        source = uploads / "policy.txt"
        source.write_text("Vendor breach policy.", encoding="utf-8")
        chunks = self.data / "chunks" / "policy_chunks.json"
        chunks.parent.mkdir()
        chunks.write_text('[{"text": "Vendor breach policy."}]', encoding="utf-8")
        SQLiteDocumentRegistry().register_document(
            "policy.txt", "policy.txt", source, source, chunks, 20, 20, "alice",
        )
        control_review.save_pending_controls([{
            "control_name": "Access review",
            "evidence": "Quarterly review",
            "recommendation": "Review access",
        }], "seed")

    def test_drill_restores_data_and_revokes_access_after_migration(self):
        report = run_rollback_drill(
            data_dir=self.data,
            postgres_url=POSTGRES_URL,
            work_dir=self.work_dir,
            key_file=self.key_file,
            users_file=self.users_file,
        )
        self.assertTrue(report["archive_sha256"])
        self.assertGreater(report["restore_file_count"], 0)
        self.assertGreaterEqual(report["access_reset"]["sessions_revoked"], 1)
        self.assertTrue(report["restore_access_reset_audited"])
        self.assertTrue(report["marker_removed"])
        self.assertEqual(report["restored_counts"]["sessions"], 0)

        import psycopg

        from app.services.auth_store import PostgresIdentityStore
        from app.services.document_registry_store import PostgresDocumentRegistry

        self.assertEqual(
            [item["username"] for item in PostgresIdentityStore(POSTGRES_URL).list_users()],
            ["alice"],
        )
        self.assertEqual(
            [item["original_filename"]
             for item in PostgresDocumentRegistry(POSTGRES_URL).load_registry()],
            ["policy.txt"],
        )

        restored = Path(report["restored_data_dir"])
        self.enterContext(
            patch.object(workspace_store, "DATABASE_PATH", restored / "state.sqlite3")
        )
        self.enterContext(
            patch.object(document_registry, "REGISTRY_FILE", restored / "documents.json")
        )
        self.enterContext(patch.object(audit_trail, "AUDIT_FILE", restored / "audit.json"))
        self.enterContext(
            patch.object(control_review, "REVIEW_QUEUE_FILE", restored / "controls.json")
        )
        self.assertIsNone(
            SQLiteIdentityStore(restored / "users.json").get_session("hash-1", time.time())
        )
        self.assertEqual(
            [item["original_filename"] for item in SQLiteDocumentRegistry().load_registry()],
            ["policy.txt"],
        )
        self.assertEqual(
            [item["control_name"] for item in control_review.load_controls()],
            ["Access review"],
        )
        actions = [item["action"] for item in audit_trail.list_audit_entries(100)]
        self.assertIn("workspace.restore_access_reset", actions)
        with psycopg.connect(POSTGRES_URL) as connection:
            self.assertEqual(connection.execute("SELECT COUNT(*) FROM users").fetchone()[0], 1)


if __name__ == "__main__":
    unittest.main()
