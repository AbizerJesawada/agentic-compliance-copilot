"""Contract tests for auditor-room access rows."""

import hashlib
import os
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from app.core import workspace_store
from app.services.auditor_room_access_store import (
    PostgresAuditorRoomAccessStore,
    SQLiteAuditorRoomAccessStore,
)


POSTGRES_URL = os.environ.get("COMPLIANCE_TEST_POSTGRES_URL", "")
SCHEMA_PATH = Path(__file__).resolve().parents[2] / "deploy" / "scaling" / "postgres" / "core.sql"


def token_hash(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


class AccessStoreContract:
    store = None

    def make_store(self):
        raise NotImplementedError

    def reset(self):
        raise NotImplementedError

    def setUp(self):
        self.store = self.make_store()
        self.reset()

    def test_publish_consume_wrong_token_expiry_and_revoke(self):
        snapshot = {"label": "Manual redaction approved", "items": [{"text": "Safe"}]}
        self.store.publish("room-1", token_hash("secret"), snapshot, 2000.0, 2)
        self.assertEqual(self.store.consume("room-1", token_hash("secret"), 1000.0), snapshot)
        self.assertIsNone(self.store.consume("room-1", token_hash("wrong"), 1000.0))
        self.assertIsNone(self.store.consume("room-1", token_hash("secret"), 2000.0))
        self.store.revoke("room-1")
        self.assertIsNone(self.store.consume("room-1", token_hash("secret"), 1000.0))

    def test_view_cap_is_enforced(self):
        snapshot = {"items": [{"text": "Safe"}]}
        self.store.publish("room-1", token_hash("secret"), snapshot, 2000.0, 2)
        self.assertIsNotNone(self.store.consume("room-1", token_hash("secret"), 1000.0))
        self.assertIsNotNone(self.store.consume("room-1", token_hash("secret"), 1000.0))
        self.assertIsNone(self.store.consume("room-1", token_hash("secret"), 1000.0))

    def test_missing_room(self):
        self.assertIsNone(self.store.consume("missing", token_hash("secret"), 1000.0))


class SQLiteAccessStoreTests(AccessStoreContract, unittest.TestCase):
    def make_store(self):
        self.directory = Path(self.enterContext(TemporaryDirectory()))
        self.enterContext(
            patch.object(workspace_store, "DATABASE_PATH", self.directory / "state.sqlite3")
        )
        workspace_store.initialize_database()
        return SQLiteAuditorRoomAccessStore()

    def reset(self):
        with workspace_store.transaction() as db:
            SQLiteAuditorRoomAccessStore._ensure(db)
            db.execute("DELETE FROM auditor_room_access")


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
class PostgresAccessStoreTests(AccessStoreContract, unittest.TestCase):
    def make_store(self):
        import psycopg

        with psycopg.connect(POSTGRES_URL) as connection:
            connection.execute(SCHEMA_PATH.read_text(encoding="utf-8"))
        return PostgresAuditorRoomAccessStore(POSTGRES_URL)

    def reset(self):
        import psycopg

        with psycopg.connect(POSTGRES_URL) as connection:
            connection.execute("TRUNCATE auditor_room_access")


if __name__ == "__main__":
    unittest.main()
