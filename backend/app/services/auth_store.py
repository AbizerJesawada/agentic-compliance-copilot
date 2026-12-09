"""Identity storage contract: users and revocable sessions.

The shipped default keeps users in the JSON file and sessions in SQLite. A
Postgres adapter exists for the multi-replica branch; it is selected only when
``COMPLIANCE_IDENTITY_BACKEND=postgres`` and a URL is configured. Password
hashing and token signing stay in :mod:`app.services.auth`.
"""

from __future__ import annotations

import json
from pathlib import Path
from time import time
from typing import Protocol

from app.core.migrations import ensure_schema_objects
from app.core.workspace_store import transaction


class IdentityStore(Protocol):
    def list_users(self) -> list[dict]: ...
    def save_users(self, users: list[dict]) -> None: ...
    def create_session(self, session_hash: str, username: str, role: str, expires_at: float) -> None: ...
    def get_session(self, session_hash: str, now: float) -> tuple[str, str] | None: ...
    def delete_session(self, session_hash: str) -> None: ...
    def delete_user_sessions(self, username: str) -> None: ...


class SQLiteIdentityStore:
    """Existing behaviour: JSON users plus SQLite auth_sessions."""

    def __init__(self, users_file: Path):
        self.users_file = Path(users_file)

    def list_users(self) -> list[dict]:
        if not self.users_file.exists():
            return []
        payload = json.loads(self.users_file.read_text(encoding="utf-8"))
        return payload if isinstance(payload, list) else []

    def save_users(self, users: list[dict]) -> None:
        self.users_file.parent.mkdir(parents=True, exist_ok=True)
        self.users_file.write_text(
            json.dumps(users, indent=2, ensure_ascii=False),
            encoding="utf-8",
        )

    def create_session(self, session_hash: str, username: str, role: str, expires_at: float) -> None:
        with transaction() as db:
            ensure_schema_objects(db, 9)
            db.execute("DELETE FROM auth_sessions WHERE expires_at <= ?", (time(),))
            db.execute(
                "INSERT OR REPLACE INTO auth_sessions VALUES (?, ?, ?, ?)",
                (session_hash, username, role, expires_at),
            )

    def get_session(self, session_hash: str, now: float) -> tuple[str, str] | None:
        with transaction() as db:
            ensure_schema_objects(db, 9)
            row = db.execute(
                "SELECT username, role FROM auth_sessions "
                "WHERE session_hash = ? AND expires_at > ?",
                (session_hash, now),
            ).fetchone()
        return None if row is None else (row[0], row[1])

    def delete_session(self, session_hash: str) -> None:
        with transaction() as db:
            ensure_schema_objects(db, 9)
            db.execute("DELETE FROM auth_sessions WHERE session_hash = ?", (session_hash,))

    def delete_user_sessions(self, username: str) -> None:
        with transaction() as db:
            ensure_schema_objects(db, 9)
            db.execute("DELETE FROM auth_sessions WHERE username = ?", (username,))


class PostgresIdentityStore:
    """Postgres users and sessions for a multi-replica deployment.

    The driver is imported lazily so the default SQLite path never depends on
    the optional scaling requirements. The schema is created on first use.
    """

    def __init__(self, url: str):
        self.url = url

    def _connect(self):
        try:
            import psycopg
        except ImportError as error:
            raise RuntimeError(
                "psycopg is required for the Postgres identity backend. "
                "Install backend/requirements-scaling.txt."
            ) from error
        return psycopg.connect(self.url)

    @staticmethod
    def _ensure_schema(cursor) -> None:
        cursor.execute(
            "CREATE TABLE IF NOT EXISTS users ("
            "username TEXT PRIMARY KEY, role TEXT NOT NULL, password_hash TEXT NOT NULL)"
        )
        cursor.execute(
            "CREATE TABLE IF NOT EXISTS auth_sessions ("
            "session_hash TEXT PRIMARY KEY, username TEXT NOT NULL, role TEXT NOT NULL, "
            "expires_at DOUBLE PRECISION NOT NULL)"
        )
        cursor.execute(
            "CREATE INDEX IF NOT EXISTS auth_sessions_username ON auth_sessions (username)"
        )
        cursor.execute(
            "CREATE INDEX IF NOT EXISTS auth_sessions_expiry ON auth_sessions (expires_at)"
        )

    def list_users(self) -> list[dict]:
        with self._connect() as connection, connection.cursor() as cursor:
            self._ensure_schema(cursor)
            cursor.execute("SELECT username, role, password_hash FROM users ORDER BY username")
            rows = cursor.fetchall()
        return [
            {"username": username, "role": role, "password_hash": password_hash}
            for username, role, password_hash in rows
        ]

    def save_users(self, users: list[dict]) -> None:
        with self._connect() as connection, connection.cursor() as cursor:
            self._ensure_schema(cursor)
            cursor.execute("DELETE FROM users")
            cursor.executemany(
                "INSERT INTO users (username, role, password_hash) VALUES (%s, %s, %s)",
                [
                    (user["username"], user["role"], user.get("password_hash", ""))
                    for user in users
                ],
            )

    def create_session(self, session_hash: str, username: str, role: str, expires_at: float) -> None:
        with self._connect() as connection, connection.cursor() as cursor:
            self._ensure_schema(cursor)
            cursor.execute("DELETE FROM auth_sessions WHERE expires_at <= %s", (time(),))
            cursor.execute(
                "INSERT INTO auth_sessions (session_hash, username, role, expires_at) "
                "VALUES (%s, %s, %s, %s) "
                "ON CONFLICT (session_hash) DO UPDATE SET "
                "username = EXCLUDED.username, role = EXCLUDED.role, "
                "expires_at = EXCLUDED.expires_at",
                (session_hash, username, role, expires_at),
            )

    def get_session(self, session_hash: str, now: float) -> tuple[str, str] | None:
        with self._connect() as connection, connection.cursor() as cursor:
            self._ensure_schema(cursor)
            cursor.execute(
                "SELECT username, role FROM auth_sessions "
                "WHERE session_hash = %s AND expires_at > %s",
                (session_hash, now),
            )
            row = cursor.fetchone()
        return None if row is None else (row[0], row[1])

    def delete_session(self, session_hash: str) -> None:
        with self._connect() as connection, connection.cursor() as cursor:
            self._ensure_schema(cursor)
            cursor.execute("DELETE FROM auth_sessions WHERE session_hash = %s", (session_hash,))

    def delete_user_sessions(self, username: str) -> None:
        with self._connect() as connection, connection.cursor() as cursor:
            self._ensure_schema(cursor)
            cursor.execute("DELETE FROM auth_sessions WHERE username = %s", (username,))
