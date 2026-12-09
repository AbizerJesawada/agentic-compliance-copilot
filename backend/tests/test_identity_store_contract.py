"""Contract tests for the identity store adapters.

SQLite/JSON is the shipped path. Postgres runs only when a test URL is set and
the optional driver is installed; the scaling workflow supplies both.
"""

import os
import time
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from app.core import workspace_store
from app.services.auth_store import PostgresIdentityStore, SQLiteIdentityStore


class IdentityStoreContract:
    """Behaviour every identity adapter must preserve."""

    store = None

    def make_store(self):
        raise NotImplementedError

    def reset(self):
        raise NotImplementedError

    def setUp(self):
        self.store = self.make_store()
        self.reset()

    def test_users_round_trip(self):
        users = [
            {"username": "alice", "role": "analyst", "password_hash": "h1"},
            {"username": "bob", "role": "reviewer", "password_hash": "h2"},
        ]
        self.store.save_users(users)
        loaded = {user["username"]: user for user in self.store.list_users()}
        self.assertEqual(set(loaded), {"alice", "bob"})
        self.assertEqual(loaded["alice"]["role"], "analyst")
        self.assertEqual(loaded["bob"]["password_hash"], "h2")

    def test_save_users_replaces_the_set(self):
        self.store.save_users([
            {"username": "alice", "role": "analyst", "password_hash": "h1"},
            {"username": "bob", "role": "reviewer", "password_hash": "h2"},
        ])
        self.store.save_users([{"username": "bob", "role": "reviewer", "password_hash": "h2"}])
        self.assertEqual([user["username"] for user in self.store.list_users()], ["bob"])

    def test_session_lifecycle(self):
        now = time.time()
        self.store.create_session("hash-1", "alice", "analyst", now + 3600)
        self.assertEqual(self.store.get_session("hash-1", now), ("alice", "analyst"))
        self.assertIsNone(self.store.get_session("missing", now))
        self.store.delete_session("hash-1")
        self.assertIsNone(self.store.get_session("hash-1", now))

    def test_expired_session_is_not_returned(self):
        now = time.time()
        self.store.create_session("expired", "alice", "analyst", now - 10)
        self.assertIsNone(self.store.get_session("expired", now))

    def test_delete_user_sessions_preserves_other_users(self):
        now = time.time()
        self.store.create_session("alice-session", "alice", "analyst", now + 3600)
        self.store.create_session("bob-session", "bob", "reviewer", now + 3600)
        self.store.delete_user_sessions("alice")
        self.assertIsNone(self.store.get_session("alice-session", now))
        self.assertEqual(self.store.get_session("bob-session", now), ("bob", "reviewer"))

    def test_session_replacement_updates_identity(self):
        now = time.time()
        self.store.create_session("shared", "alice", "analyst", now + 3600)
        self.store.create_session("shared", "bob", "reviewer", now + 3600)
        self.assertEqual(self.store.get_session("shared", now), ("bob", "reviewer"))

    def test_schema_initialization_is_idempotent(self):
        self.store.list_users()
        self.store.list_users()
        self.store.create_session("idempotent", "alice", "analyst", time.time() + 60)
        self.assertEqual(self.store.get_session("idempotent", time.time()), ("alice", "analyst"))


class SQLiteIdentityStoreTests(IdentityStoreContract, unittest.TestCase):
    def make_store(self):
        self.directory = Path(self.enterContext(TemporaryDirectory()))
        self.enterContext(
            patch.object(workspace_store, "DATABASE_PATH", self.directory / "state.sqlite3")
        )
        workspace_store.initialize_database()
        return SQLiteIdentityStore(self.directory / "users.json")

    def reset(self):
        self.store.save_users([])
        with workspace_store.transaction() as db:
            db.execute("DELETE FROM auth_sessions")


def _postgres_available() -> bool:
    if not os.environ.get("COMPLIANCE_TEST_POSTGRES_URL"):
        return False
    try:
        import psycopg  # noqa: F401
    except ImportError:
        return False
    return True


@unittest.skipUnless(
    _postgres_available(),
    "set COMPLIANCE_TEST_POSTGRES_URL and install backend/requirements-scaling.txt",
)
class PostgresIdentityStoreTests(IdentityStoreContract, unittest.TestCase):
    def make_store(self):
        return PostgresIdentityStore(os.environ["COMPLIANCE_TEST_POSTGRES_URL"])

    def reset(self):
        self.store.list_users()
        import psycopg

        with psycopg.connect(os.environ["COMPLIANCE_TEST_POSTGRES_URL"]) as connection, \
                connection.cursor() as cursor:
            cursor.execute("DELETE FROM auth_sessions")
            cursor.execute("DELETE FROM users")


if __name__ == "__main__":
    unittest.main()
