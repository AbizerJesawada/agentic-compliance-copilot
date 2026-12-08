"""Workspace authentication with signed, persistent revocable sessions.

There are no built-in credentials. Create accounts with
``python -m app.create_user`` or provide ``COMPLIANCE_DEMO_PASSWORD`` to the
explicit demo bootstrap script.
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import hmac
import json
import os
import secrets
from datetime import datetime, timedelta, timezone
from pathlib import Path

from app.core.config import settings
from app.core.migrations import ensure_schema_objects
from app.core.workspace_store import transaction

SESSION_COOKIE = "compliance_session"

USERS_FILE = settings.users_file
TOKEN_SECRET = settings.resolved_token_secret()
TOKEN_TTL_HOURS = settings.token_ttl_hours
MIN_PASSWORD_LENGTH = 12

# A fixed dummy hash keeps failed-login timing close to a successful lookup.
_DUMMY_HASH = "scrypt$" + ("0" * 32) + "$" + ("0" * 128)


def hash_password(password: str) -> str:
    salt = secrets.token_bytes(16)
    digest = hashlib.scrypt(password.encode(), salt=salt, n=16384, r=8, p=1)
    return f"scrypt${salt.hex()}${digest.hex()}"


def verify_password(password: str, stored_hash: str) -> bool:
    try:
        if stored_hash.startswith("scrypt$"):
            _, salt, digest = stored_hash.split("$")
            computed = hashlib.scrypt(
                password.encode(), salt=bytes.fromhex(salt), n=16384, r=8, p=1,
            ).hex()
        else:
            salt, digest = stored_hash.split("$")
            computed = hashlib.sha256(f"{salt}:{password}".encode()).hexdigest()
    except (ValueError, TypeError):
        return False
    return hmac.compare_digest(computed, digest)


def validate_password(password: str) -> None:
    if len(password) < MIN_PASSWORD_LENGTH:
        raise ValueError(f"Password must contain at least {MIN_PASSWORD_LENGTH} characters.")
    if password.lower() in {"password1234", "admin1234567", "changeme1234"}:
        raise ValueError("Choose a password that is not a common default.")


def load_users() -> list[dict]:
    if not USERS_FILE.exists():
        return []
    payload = json.loads(USERS_FILE.read_text(encoding="utf-8"))
    return payload if isinstance(payload, list) else []


def save_users(users: list[dict]) -> None:
    USERS_FILE.parent.mkdir(parents=True, exist_ok=True)
    USERS_FILE.write_text(
        json.dumps(users, indent=2, ensure_ascii=False),
        encoding="utf-8",
    )


def create_user(username: str, password: str, role: str) -> dict:
    validate_password(password)
    if role not in {"analyst", "reviewer", "admin"}:
        raise ValueError("Role must be analyst, reviewer, or admin.")
    users = [user for user in load_users() if user.get("username") != username]
    record = {"username": username, "role": role, "password_hash": hash_password(password)}
    users.append(record)
    save_users(users)
    # Account creation doubles as password/role replacement in the CLI. Revoke
    # all existing sessions so replacing credentials never preserves old access.
    with transaction() as db:
        ensure_schema_objects(db, 9)
        db.execute("DELETE FROM auth_sessions WHERE username = ?", (username,))
    return {"username": username, "role": role}


def authenticate_user(username: str, password: str) -> dict | None:
    users = load_users()
    candidate = next((user for user in users if user.get("username") == username), None)
    stored_hash = candidate["password_hash"] if candidate else _DUMMY_HASH
    valid = verify_password(password, stored_hash)
    if not candidate or not valid:
        return None
    return {"username": candidate["username"], "role": candidate["role"]}


def create_token(username: str, role: str) -> str:
    payload = {
        "session_id": secrets.token_urlsafe(32),
        "username": username,
        "role": role,
        "expires_at": (
            datetime.now(timezone.utc) + timedelta(hours=TOKEN_TTL_HOURS)
        ).isoformat(),
    }
    encoded_payload = base64.urlsafe_b64encode(
        json.dumps(payload, sort_keys=True).encode(),
    ).decode("ascii")
    signature = hmac.new(
        TOKEN_SECRET.encode(),
        encoded_payload.encode(),
        hashlib.sha256,
    ).hexdigest()
    token = f"{signature}.{encoded_payload}"
    now = datetime.now(timezone.utc).timestamp()
    with transaction() as db:
        ensure_schema_objects(db, 9)
        db.execute("DELETE FROM auth_sessions WHERE expires_at <= ?", (now,))
        db.execute(
            "INSERT INTO auth_sessions VALUES (?, ?, ?, ?)",
            (_token_hash(token), username, role, datetime.fromisoformat(payload["expires_at"]).timestamp()),
        )
    return token


def _token_hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def revoke_token(token: str) -> None:
    with transaction() as db:
        ensure_schema_objects(db, 9)
        db.execute("DELETE FROM auth_sessions WHERE session_hash = ?", (_token_hash(token),))


def verify_token(token: str) -> dict | None:
    try:
        signature, encoded_payload = token.split(".", 1)
    except (ValueError, AttributeError):
        return None
    if not signature.isascii() or not encoded_payload.isascii():
        return None
    expected_signature = hmac.new(
        TOKEN_SECRET.encode(),
        encoded_payload.encode(),
        hashlib.sha256,
    ).hexdigest()
    if not hmac.compare_digest(signature, expected_signature):
        return None
    try:
        payload = json.loads(base64.urlsafe_b64decode(encoded_payload))
        if not isinstance(payload, dict):
            return None
        expires_at = datetime.fromisoformat(payload["expires_at"])
    except (binascii.Error, KeyError, TypeError, ValueError):
        return None
    if expires_at.tzinfo is None or datetime.now(timezone.utc) >= expires_at:
        return None
    with transaction() as db:
        ensure_schema_objects(db, 9)
        session = db.execute(
            "SELECT username, role FROM auth_sessions WHERE session_hash = ? AND expires_at > ?",
            (_token_hash(token), datetime.now(timezone.utc).timestamp()),
        ).fetchone()
    if not session or session != (payload.get("username"), payload.get("role")):
        return None
    return payload


def bootstrap_demo_users() -> list[dict]:
    """Create the three demo roles only when an explicit password is supplied."""
    password = os.getenv("COMPLIANCE_DEMO_PASSWORD", "")
    if not password:
        raise RuntimeError("Set COMPLIANCE_DEMO_PASSWORD to create demo accounts.")
    validate_password(password)
    users = load_users()
    existing = {user.get("username") for user in users}
    for username, role in (("admin", "admin"), ("reviewer", "reviewer"), ("analyst", "analyst")):
        if username not in existing:
            users.append({"username": username, "role": role, "password_hash": hash_password(password)})
    save_users(users)
    return [{"username": user["username"], "role": user["role"]} for user in users]
