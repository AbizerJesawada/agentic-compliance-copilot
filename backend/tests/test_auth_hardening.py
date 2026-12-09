"""Focused regressions: cookie sessions, revocation, CSRF and shared budgets."""
import concurrent.futures
import hashlib
import os
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.api.access import CurrentUser
from app.api.authentication import router
from app.core import workspace_store
from app.core.config import Settings
from app.core.workflow_limits import SQLiteWorkflowLimiter, workflow_limiter
from app.services import auth


class AuthHardeningTests(unittest.TestCase):
    def setUp(self):
        self.directory = Path(self.enterContext(TemporaryDirectory()))
        self.enterContext(patch.object(workspace_store, "DATABASE_PATH", self.directory / "state.sqlite3"))
        self.enterContext(patch.object(auth, "USERS_FILE", self.directory / "users.json"))
        self.enterContext(patch("app.api.authentication.log_action"))
        with workflow_limiter.lock:
            workflow_limiter.requests.clear()
        auth.create_user("alice", "correct-horse-battery", "analyst")
        app = FastAPI()
        app.include_router(router)

        @app.post("/unsafe")
        def unsafe(user: CurrentUser):
            return user

        self.app = app
        self.client = self.enterContext(TestClient(app))
        self.origin = {"Origin": "http://localhost:3000"}

    def login(self):
        return self.client.post("/documents/auth/login", json={
            "username": "alice", "password": "correct-horse-battery",
        }, headers=self.origin)

    def test_legacy_sha256_password_hash_is_rejected(self):
        legacy = "salt$" + hashlib.sha256(b"salt:correct-horse-battery").hexdigest()
        self.assertFalse(auth.verify_password("correct-horse-battery", legacy))

    def test_cookie_restore_csrf_logout_revokes_bearer(self):
        response = self.login()
        self.assertEqual(response.status_code, 200, response.text)
        cookie = response.headers["set-cookie"].lower()
        self.assertIn("httponly", cookie)
        self.assertIn("samesite=lax", cookie)
        token = response.json()["token"]
        self.assertEqual(self.client.get("/documents/auth/me").json()["user"]["username"], "alice")
        self.assertEqual(self.client.post("/unsafe").status_code, 403)
        self.assertEqual(self.client.post("/unsafe", headers={"Origin": "https://evil.example"}).status_code, 403)
        self.assertEqual(self.client.post("/unsafe", headers=self.origin).status_code, 200)
        self.assertEqual(self.client.post("/documents/auth/logout", headers=self.origin).status_code, 200)
        self.assertEqual(self.client.get("/documents/auth/me").status_code, 401)
        self.assertIsNone(auth.verify_token(token))
        self.assertEqual(self.client.get("/documents/auth/me", headers={"Authorization": "Bearer " + token}).status_code, 401)

    def test_sessions_shared_across_clients_and_expiry_and_role_change(self):
        token = self.login().json()["token"]
        with TestClient(self.app) as second:
            headers = {"Authorization": "Bearer " + token}
            self.assertEqual(second.post("/unsafe", headers=headers).status_code, 200)
            auth.save_users([{"username": "alice", "role": "reviewer", "password_hash": "unused"}])
            self.assertEqual(second.get("/documents/auth/me", headers=headers).status_code, 401)
        with patch.object(auth, "TOKEN_TTL_HOURS", -1):
            expired = auth.create_token("alice", "analyst")
        self.assertIsNone(auth.verify_token(expired))
        self.assertIsNotNone(auth.verify_token(token))

    def test_password_replacement_revokes_every_session(self):
        first = self.login().json()["token"]
        second = self.login().json()["token"]
        auth.create_user("alice", "a-new-correct-password", "analyst")
        self.assertIsNone(auth.verify_token(first))
        self.assertIsNone(auth.verify_token(second))
        self.assertEqual(self.client.get("/documents/auth/me").status_code, 401)

    def test_forged_cookie_and_stateless_tokens_fail_closed(self):
        token = self.login().json()["token"]
        with TestClient(self.app) as other:
            for candidate in ("garbage", "x" + token[1:], "☃"):
                if candidate.isascii():
                    response = other.get("/documents/auth/me", headers={"Cookie": f"{auth.SESSION_COOKIE}={candidate}"})
                    self.assertEqual(response.status_code, 401)
                self.assertIsNone(auth.verify_token(candidate))
            auth.revoke_token(token)
            # Correct signature and unexpired payload are not enough without a live row.
            self.assertIsNone(auth.verify_token(token))
            self.assertEqual(other.get("/documents/auth/me", headers={"Authorization": "Bearer " + token}).status_code, 401)

    def test_bearer_logout_without_cookie_or_origin(self):
        token = self.login().json()["token"]
        with TestClient(self.app) as other:
            response = other.post("/documents/auth/logout", headers={"Authorization": "Bearer " + token})
            self.assertEqual(response.status_code, 200)
        self.assertIsNone(auth.verify_token(token))

    def test_login_rejects_foreign_origin_and_secure_cookie_in_production(self):
        rejected = self.client.post("/documents/auth/login", json={
            "username": "alice", "password": "correct-horse-battery",
        }, headers={"Origin": "https://evil.example"})
        self.assertEqual(rejected.status_code, 403)
        settings = Settings(environment="production", token_secret="a" * 64,
                            cors_origins=("https://workspace.example",))
        with patch("app.api.authentication.settings", settings):
            response = self.login()
        self.assertIn("Secure", response.headers["set-cookie"])

    def test_ip_spraying_and_account_throttles_are_separate(self):
        for number in range(10):
            response = self.client.post("/documents/auth/login", json={
                "username": f"unknown{number}", "password": "wrong",
            })
            self.assertEqual(response.status_code, 401)
        self.assertEqual(self.login().status_code, 429)
        # A different IP still cannot bypass the account budget.
        limiter = SQLiteWorkflowLimiter()
        limiter.requests.clear()
        for number in range(10):
            self.assertEqual(limiter.reserve([(f"ip{number}", "login_ip", 10),
                                              ("alice", "login_account", 10)])[0], 0)
        self.assertGreater(limiter.reserve([("new-ip", "login_ip", 10),
                                           ("alice", "login_account", 10)])[0], 0)

    def test_persistent_limits_are_atomic_and_expire(self):
        now = [1000.0]
        def attempt(_):
            return SQLiteWorkflowLimiter(clock=lambda: now[0]).retry_after("alice", "upload", 3)
        with concurrent.futures.ThreadPoolExecutor(max_workers=8) as pool:
            results = list(pool.map(attempt, range(16)))
        self.assertEqual(results.count(0), 3)
        second = SQLiteWorkflowLimiter(clock=lambda: now[0])
        self.assertEqual(second.blocked_for("alice", "upload", 3), 60)
        now[0] += 60
        self.assertEqual(second.retry_after("alice", "upload", 3), 0)


class SettingsHardeningTests(unittest.TestCase):
    def test_production_missing_secret_and_bad_limits_fail_closed(self):
        for secret in ("", "short", "replace-with-" + "x" * 64):
            with self.assertRaises(ValueError):
                Settings(environment="production", token_secret=secret,
                         cors_origins=("https://workspace.example",))
        for kwargs in ({"token_ttl_hours": 0}, {"max_upload_bytes": -1},
                       {"monitor_interval_seconds": 0}, {"max_conversation_messages": 0},
                       {"cors_origins": ("*",)}):
            with self.assertRaises(ValueError):
                Settings(**kwargs)
        with patch.dict(os.environ, {"TOKEN_TTL_HOURS": "not-an-int"}):
            with self.assertRaises(ValueError):
                Settings()

    def test_dotenv_loaded_before_settings_construction(self):
        # Exercise actual module import while substituting dotenv's file loader;
        # never write/replace a developer's real .env.
        import importlib.util
        import app.core.config as config
        spec = importlib.util.spec_from_file_location("dotenv_order_fixture", config.__file__)
        module = importlib.util.module_from_spec(spec)
        import sys
        def load(*args, **kwargs):
            self.assertFalse(kwargs["override"])
            os.environ["COMPLIANCE_MAX_UPLOAD_BYTES"] = "12345"
        with patch.dict(os.environ), patch("dotenv.load_dotenv", side_effect=load):
            with patch.dict(sys.modules, {spec.name: module}):
                spec.loader.exec_module(module)
            self.assertEqual(module.settings.max_upload_bytes, 12345)
