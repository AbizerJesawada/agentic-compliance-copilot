"""Storage invariants any future multi-replica adapter must preserve.

The current adapter is SQLite. These tests freeze the properties the rest of the
application relies on before a second adapter is introduced: atomic transactions,
serialized writers, idempotent migrations and the restore access-reset gate.
SQLite-specific pragmas are isolated in one test and are not part of the adapter
contract.
"""

import json
import threading
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from app.core import workspace_store


class StorageContractTests(unittest.TestCase):
    def setUp(self):
        self.directory = Path(self.enterContext(TemporaryDirectory()))
        self.database = self.directory / "state.sqlite3"
        self.enterContext(
            patch.object(workspace_store, "DATABASE_PATH", self.database)
        )
        workspace_store.initialize_database()

    def _state_value(self, key: str):
        with workspace_store.transaction() as db:
            row = db.execute(
                "SELECT payload FROM workspace_state WHERE state_key = ?",
                (key,),
            ).fetchone()
        return None if row is None else json.loads(row[0])

    def test_sqlite_pragmas(self):
        with workspace_store.transaction() as db:
            journal = db.execute("PRAGMA journal_mode").fetchone()[0]
            foreign_keys = db.execute("PRAGMA foreign_keys").fetchone()[0]
            busy_timeout = db.execute("PRAGMA busy_timeout").fetchone()[0]
        self.assertEqual(str(journal).lower(), "wal")
        self.assertEqual(foreign_keys, 1)
        self.assertGreaterEqual(busy_timeout, 15000)

    def test_transaction_rolls_back_all_writes_on_exception(self):
        with self.assertRaises(RuntimeError):
            with workspace_store.transaction() as db:
                db.execute(
                    "INSERT INTO workspace_state (state_key, payload) VALUES (?, ?)",
                    ("contract.rollback", json.dumps("written")),
                )
                raise RuntimeError("forced rollback")
        self.assertIsNone(self._state_value("contract.rollback"))

    def test_concurrent_increments_are_serialized(self):
        with workspace_store.transaction() as db:
            db.execute(
                "INSERT INTO workspace_state (state_key, payload) VALUES (?, ?)",
                ("contract.counter", json.dumps(0)),
            )

        errors: list[BaseException] = []

        def bump() -> None:
            try:
                for _ in range(25):
                    with workspace_store.transaction() as db:
                        row = db.execute(
                            "SELECT payload FROM workspace_state WHERE state_key = ?",
                            ("contract.counter",),
                        ).fetchone()
                        value = json.loads(row[0])
                        db.execute(
                            "UPDATE workspace_state SET payload = ? WHERE state_key = ?",
                            (json.dumps(value + 1), "contract.counter"),
                        )
            except BaseException as error:  # surfaced by the assertion below
                errors.append(error)

        threads = [threading.Thread(target=bump) for _ in range(4)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=30)
        self.assertEqual(errors, [])
        self.assertEqual(self._state_value("contract.counter"), 100)

    def test_migrations_are_idempotent(self):
        with workspace_store.transaction() as db:
            before = db.execute("SELECT COUNT(*) FROM schema_migrations").fetchone()[0]
        self.assertEqual(workspace_store.initialize_database(), [])
        self.assertEqual(workspace_store.initialize_database(), [])
        with workspace_store.transaction() as db:
            after = db.execute("SELECT COUNT(*) FROM schema_migrations").fetchone()[0]
        self.assertEqual(before, after)

    def test_restore_access_pending_marker_fails_closed(self):
        marker = self.directory / ".restore-access-pending"
        marker.write_text("pending", encoding="utf-8")
        try:
            with self.assertRaises(RuntimeError):
                with workspace_store.transaction():
                    pass
        finally:
            marker.unlink()
        with workspace_store.transaction() as db:
            self.assertEqual(db.execute("SELECT 1").fetchone()[0], 1)


if __name__ == "__main__":
    unittest.main()
