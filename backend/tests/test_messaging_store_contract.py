"""Contract tests for conversation and feedback storage adapters."""

import os
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import patch

from app.core import workspace_store
from app.services import conversation_memory, user_feedback
from app.services.messaging_store import PostgresMessagingStore, SQLiteMessagingStore


POSTGRES_URL = os.environ.get("COMPLIANCE_TEST_POSTGRES_URL", "")
SCHEMA_PATH = Path(__file__).resolve().parents[2] / "deploy" / "scaling" / "postgres" / "core.sql"


class MessagingStoreContract:
    store = None

    def make_store(self):
        raise NotImplementedError

    def reset(self):
        raise NotImplementedError

    def setUp(self):
        self.store = self.make_store()
        self.reset()

    def test_conversation_round_trip(self):
        self.store.save_conversation_turn("session-1", "First question", "First answer", "alice")
        self.store.save_conversation_turn("session-1", "Second question", "Second answer", "alice")
        messages = self.store.load_conversation("session-1", "alice")
        self.assertEqual([message["role"] for message in messages],
                         ["user", "assistant", "user", "assistant"])
        self.assertEqual(messages[0]["content"], "First question")
        self.assertEqual(messages[-1]["content"], "Second answer")

    def test_conversation_sessions_summary(self):
        self.store.save_conversation_turn("session-1", "First question", "First answer", "alice")
        sessions = self.store.list_conversation_sessions("alice")
        self.assertEqual(len(sessions), 1)
        self.assertEqual(sessions[0]["session_id"], "session-1")
        self.assertEqual(sessions[0]["title"], "First question")
        self.assertEqual(sessions[0]["last_message"], "First answer")
        self.assertEqual(sessions[0]["message_count"], 2)

    def test_conversation_is_owner_scoped(self):
        self.store.save_conversation_turn("shared", "Alice question", "Alice answer", "alice")
        self.store.save_conversation_turn("shared", "Bob question", "Bob answer", "bob")
        alice = self.store.load_conversation("shared", "alice")
        bob = self.store.load_conversation("shared", "bob")
        self.assertEqual([message["content"] for message in alice], ["Alice question", "Alice answer"])
        self.assertEqual([message["content"] for message in bob], ["Bob question", "Bob answer"])

    def test_feedback_round_trip_and_filter(self):
        helpful = self.store.save_answer_feedback("session-1", "q1", True, "alice", "useful")
        unhelpful = self.store.save_answer_feedback("session-1", "q2", False, "alice", None)
        self.assertTrue(helpful["helpful"])
        self.assertFalse(unhelpful["helpful"])

        all_feedback = self.store.list_answer_feedback("alice")
        self.assertEqual({item["id"] for item in all_feedback}, {helpful["id"], unhelpful["id"]})
        only_helpful = self.store.list_answer_feedback("alice", helpful=True)
        self.assertEqual([item["id"] for item in only_helpful], [helpful["id"]])

    def test_feedback_legacy_opt_in(self):
        self.store.save_answer_feedback(None, "legacy question", True, "legacy", None)
        self.assertEqual(self.store.list_answer_feedback("alice"), [])
        self.assertEqual(len(self.store.list_answer_feedback("alice", include_legacy=True)), 1)


class SQLiteMessagingStoreTests(MessagingStoreContract, unittest.TestCase):
    def make_store(self):
        self.directory = Path(self.enterContext(TemporaryDirectory()))
        self.enterContext(
            patch.object(workspace_store, "DATABASE_PATH", self.directory / "state.sqlite3")
        )
        self.enterContext(
            patch.object(user_feedback, "FEEDBACK_FILE_PATH", self.directory / "feedback.json")
        )
        workspace_store.initialize_database()
        return SQLiteMessagingStore()

    def reset(self):
        with workspace_store.transaction() as db:
            conversation_memory._ensure(db)
            user_feedback._ensure(db)
            db.execute("DELETE FROM conversation_messages")
            db.execute("DELETE FROM answer_feedback")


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
class PostgresMessagingStoreTests(MessagingStoreContract, unittest.TestCase):
    def make_store(self):
        import psycopg

        with psycopg.connect(POSTGRES_URL) as connection:
            connection.execute(SCHEMA_PATH.read_text(encoding="utf-8"))
        return PostgresMessagingStore(POSTGRES_URL)

    def reset(self):
        import psycopg

        with psycopg.connect(POSTGRES_URL) as connection:
            connection.execute("TRUNCATE conversation_messages, answer_feedback RESTART IDENTITY")


@unittest.skipUnless(_postgres_available(), "set COMPLIANCE_TEST_POSTGRES_URL and install requirements-scaling")
class MessagingApiWiringTests(unittest.TestCase):
    def setUp(self):
        import psycopg

        with psycopg.connect(POSTGRES_URL) as connection:
            connection.execute(SCHEMA_PATH.read_text(encoding="utf-8"))
            connection.execute(
                "TRUNCATE conversation_messages, answer_feedback RESTART IDENTITY"
            )
        self.settings = SimpleNamespace(
            storage_backend="postgres", postgres_url=POSTGRES_URL,
        )

    def test_service_functions_use_postgres(self):
        with patch.object(conversation_memory, "settings", self.settings), patch.object(
            user_feedback, "settings", self.settings,
        ):
            conversation_memory.save_conversation_turn(
                "session-1", "Question", "Answer", "alice",
            )
            self.assertEqual(
                [item["content"] for item in conversation_memory.load_conversation(
                    "session-1", "alice",
                )],
                ["Question", "Answer"],
            )
            self.assertEqual(
                [item["session_id"] for item in conversation_memory.list_conversation_sessions("alice")],
                ["session-1"],
            )
            feedback = user_feedback.save_answer_feedback(
                "session-1", "Question", True, "alice", "useful",
            )
            self.assertTrue(feedback["helpful"])
            self.assertEqual(
                [item["query"] for item in user_feedback.list_answer_feedback("alice")],
                ["Question"],
            )
        import psycopg

        with psycopg.connect(POSTGRES_URL) as connection:
            self.assertEqual(
                connection.execute("SELECT COUNT(*) FROM conversation_messages").fetchone()[0], 2,
            )
            self.assertEqual(
                connection.execute("SELECT COUNT(*) FROM answer_feedback").fetchone()[0], 1,
            )


if __name__ == "__main__":
    unittest.main()
