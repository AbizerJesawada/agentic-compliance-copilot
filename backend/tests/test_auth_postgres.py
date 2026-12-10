"""Auth-path proof for the Postgres identity backend.

Runs only when the test process is configured with the Postgres backend and a
reachable URL. The scaling workflow supplies both.
"""

import os
import unittest
from unittest.mock import patch

from app.services import auth


POSTGRES_URL = os.environ.get("COMPLIANCE_TEST_POSTGRES_URL", "")


@unittest.skipUnless(
    POSTGRES_URL and auth.settings.identity_backend == "postgres",
    "set COMPLIANCE_IDENTITY_BACKEND=postgres and COMPLIANCE_TEST_POSTGRES_URL",
)
class PostgresAuthTests(unittest.TestCase):
    def setUp(self):
        from app.services.auth_store import PostgresIdentityStore

        store = PostgresIdentityStore(POSTGRES_URL)
        store.list_users()
        import psycopg

        with psycopg.connect(POSTGRES_URL) as connection, connection.cursor() as cursor:
            cursor.execute("DELETE FROM auth_sessions")
            cursor.execute("DELETE FROM users")

    def test_create_authenticate_token_and_role_replacement(self):
        auth.create_user("pg-user", "long-test-password", "analyst")
        self.assertEqual(
            auth.authenticate_user("pg-user", "long-test-password"),
            {"username": "pg-user", "role": "analyst"},
        )
        self.assertIsNone(auth.authenticate_user("pg-user", "wrong-password"))

        token = auth.create_token("pg-user", "analyst")
        self.assertEqual(auth.verify_token(token)["username"], "pg-user")
        auth.revoke_token(token)
        self.assertIsNone(auth.verify_token(token))

        second = auth.create_token("pg-user", "analyst")
        auth.create_user("pg-user", "another-long-password", "reviewer")
        self.assertIsNone(auth.verify_token(second))
        self.assertEqual(
            auth.authenticate_user("pg-user", "another-long-password")["role"],
            "reviewer",
        )

    def test_expired_token_is_rejected(self):
        auth.create_user("pg-expiry", "long-test-password", "analyst")
        with patch.object(auth, "TOKEN_TTL_HOURS", 0):
            token = auth.create_token("pg-expiry", "analyst")
        self.assertIsNone(auth.verify_token(token))


if __name__ == "__main__":
    unittest.main()
