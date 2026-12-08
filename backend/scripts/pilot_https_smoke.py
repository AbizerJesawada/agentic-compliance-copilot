"""LOCAL synthetic HTTPS pilot. No machine trust changes or production data.

Reusable recovery interface: with PilotStack() as pilot: pilot.start(); ...
compose() returns CompletedProcess[str]; never print its output (may contain data).
State and generated secrets intentionally stay in an ignored local directory.
"""
from __future__ import annotations

import argparse
import base64
from contextlib import AbstractContextManager
import json
import os
from pathlib import Path
import secrets
import socket
import ssl
import subprocess
import time
from typing import Any

import httpx

ROOT = Path(__file__).resolve().parents[2]
ORIGIN = "https://localhost:8443"
WRITERS = ("backend", "monitor-worker", "document-worker")


class PilotStack(AbstractContextManager):
    def __init__(self, root: Path = ROOT, *, keep: bool = False):
        self.ROOT = Path(root).resolve()
        self.project = "compliance-pilot-" + secrets.token_hex(8)
        self.state = self.ROOT / (".pilot-state-" + self.project.removeprefix("compliance-pilot-"))
        self.environment = dict(os.environ)
        # Never inherit Compose selection or provider credentials from the host.
        for name in list(self.environment):
            if name.startswith("COMPOSE_"):
                self.environment.pop(name)
        self.environment.update({
            "COMPOSE_PROJECT_NAME": self.project,
            "PILOT_ENV_FILE": str(self.state / ".env"),
            "PILOT_ARCHIVE_DIR": str(self.state / "archives"),
            "PILOT_BACKUP_KEY_FILE": str(self.state / "backup.key"),
            "PILOT_WORKSPACE_VOLUME": self.project + "_workspace_data",
        })
        self.keep = keep
        self._entered = False
        self._started = False
        self._secret_values: list[str] = []
        self._workspace_volumes = {self.environment["PILOT_WORKSPACE_VOLUME"]}

    def _log(self, text: str) -> None:
        for secret in self._secret_values:
            text = text.replace(secret, "[REDACTED]")
        with (self.state / "smoke.log").open("a", encoding="utf-8") as stream:
            stream.write(text + "\n")

    def _run(self, args: list[str], *, check: bool = True, input: str | None = None,
             log_output: bool = False) -> subprocess.CompletedProcess[str]:
        result = subprocess.run(args, cwd=self.ROOT, env=self.environment, input=input,
                                text=True, capture_output=True, encoding="utf-8", errors="replace")
        if self._entered:
            # Do not log argv/stdin: maintenance or seed callers may pass secrets.
            self._log(f"operation={args[0]} exit={result.returncode}")
            if log_output:
                self._log(result.stdout + result.stderr)
        if check and result.returncode:
            raise RuntimeError(f"{args[0]} failed (exit {result.returncode}); inspect local runtime permissions/configuration")
        return result

    def compose(self, *args: str, check: bool = True, input: str | None = None,
                log_output: bool = False) -> subprocess.CompletedProcess[str]:
        return self._run(["docker", "compose", "--project-name", self.project,
                          "--file", str(self.ROOT / "deploy/pilot/compose.yml"), *args],
                         check=check, input=input, log_output=log_output)

    def compose_json(self, *args: str) -> Any:
        """Parse stdout without recording it (e.g. ps --format json).

        Compose ps emits either one JSON array or newline-delimited objects.
        """
        text = self.compose(*args).stdout.strip()
        if not text:
            return []
        try:
            return json.loads(text)
        except json.JSONDecodeError:
            return [json.loads(line) for line in text.splitlines() if line.strip()]

    @property
    def workspace_volume(self) -> str:
        return self.environment["PILOT_WORKSPACE_VOLUME"]

    def create_workspace_volume(self, suffix: str = "restore") -> str:
        """Create and select an empty, project-labelled recovery volume.

        Stop writers first. Restart with compose('up', '-d', '--force-recreate',
        *WRITERS). Both old/new owned workspace volumes are removed on exit.
        """
        if not suffix.isalnum():
            raise ValueError("Volume suffix must be alphanumeric")
        name = f"{self.project}_workspace_{suffix}"
        if self._run(["docker", "volume", "ls", "-q", "--filter", f"name={name}"]).stdout.strip():
            raise RuntimeError("Refusing existing recovery volume")
        self._run(["docker", "volume", "create", "--label", f"com.docker.compose.project={self.project}",
                   "--label", "com.docker.compose.volume=workspace_data", name])
        self._workspace_volumes.add(name)
        self.environment["PILOT_WORKSPACE_VOLUME"] = name
        return name

    def use_workspace_volume(self, name: str) -> None:
        if name not in self._workspace_volumes:
            raise ValueError("Only this context's owned workspace volumes may be selected")
        self.environment["PILOT_WORKSPACE_VOLUME"] = name

    def __enter__(self) -> "PilotStack":
        ignored = self._run(["git", "check-ignore", "--quiet", str(self.state / ".env")], check=False)
        if ignored.returncode != 0:
            raise RuntimeError("Refusing secrets: .pilot-state-*/ must be ignored by Git first")
        self._run(["docker", "version"])
        for resource, command in (
            ("containers", ["docker", "ps", "-aq", "--filter", f"label=com.docker.compose.project={self.project}"]),
            ("volumes", ["docker", "volume", "ls", "-q", "--filter", f"name={self.project}"]),
            ("networks", ["docker", "network", "ls", "-q", "--filter", f"label=com.docker.compose.project={self.project}"]),
        ):
            if self._run(command).stdout.strip():
                raise RuntimeError(f"Refusing existing project {resource}: {self.project}")
        # No reuse of an occupied host port, even if the occupant is another pilot.
        with socket.socket() as probe:
            probe.bind(("127.0.0.1", 8443))
        self.state.mkdir(mode=0o700)
        (self.state / "archives").mkdir(mode=0o700)
        token = secrets.token_hex(32)
        backup_key = base64.urlsafe_b64encode(secrets.token_bytes(32)).decode("ascii")
        self._secret_values.extend([token, backup_key])
        settings = {
            "TOKEN_SECRET": token, "COMPLIANCE_ENV": "production",
            "COMPLIANCE_CORS_ORIGINS": ORIGIN, "COMPLIANCE_DEMO_ACCOUNTS": "0",
            "COMPLIANCE_DEMO_PASSWORD": "", "GOOGLE_API_KEY": "", "OPENAI_API_KEY": "",
            "ANTHROPIC_API_KEY": "", "COMPLIANCE_GITHUB_TOKEN": "", "OLLAMA_BASE_URL": "",
            "COMPLIANCE_NLI": "0", "COMPLIANCE_RERANK": "0", "COMPLIANCE_LEARNED_RERANK": "0",
            "HF_HUB_OFFLINE": "1", "TRANSFORMERS_OFFLINE": "1", "COMPLIANCE_LOG_LEVEL": "WARNING",
        }
        for path, content in ((self.state / ".env", "".join(f"{k}={v}\n" for k, v in settings.items())),
                              (self.state / "backup.key", backup_key + "\n")):
            with path.open("x", encoding="utf-8") as stream:
                stream.write(content)
            path.chmod(0o600)
        self._entered = True
        self._log(f"LOCAL synthetic project={self.project}; no customer data")
        return self

    def start(self, *, build: bool = True) -> None:
        if not self._entered:
            raise RuntimeError("Enter PilotStack before starting")
        # Mark before up: partial startup must also be cleaned up.
        self._started = True
        if build:
            self.compose("build", log_output=True)
        self.compose("up", "--detach", "--wait", "--wait-timeout", "240", log_output=True)
        self.cert()
        deadline = time.monotonic() + 120
        last_status = "no HTTPS response"
        with self.client() as client:
            while time.monotonic() < deadline:
                try:
                    health = client.get("/healthz").status_code
                    ready = client.get("/api/ready").status_code
                    last_status = f"gateway={health}, API={ready}"
                    if health == 200 and ready == 200:
                        self._log("HTTPS proxy and API ready")
                        return
                except httpx.TransportError as error:
                    last_status = type(error).__name__ + ": " + str(error)[:240]
                time.sleep(1)
        self._log("Readiness failure: " + last_status)
        raise RuntimeError("Pilot HTTPS readiness timed out; " + last_status)

    def cert(self) -> Path:
        """Copy the dedicated local CA; trust is scoped to each returned client."""
        target = self.state / "caddy-root.crt"
        if target.is_file():
            return target
        deadline = time.monotonic() + 60
        while time.monotonic() < deadline:
            copied = self.compose("cp", "proxy:/data/caddy/pki/authorities/local/root.crt", str(target), check=False)
            if copied.returncode == 0 and target.is_file():
                return target
            time.sleep(1)
        raise RuntimeError("Caddy local CA was not generated")

    def client(self, **kwargs: Any) -> httpx.Client:
        context = ssl.create_default_context(cafile=str(self.cert()))
        return httpx.Client(base_url=ORIGIN, verify=context, trust_env=False,
                            timeout=20, follow_redirects=False, **kwargs)

    def seed_accounts(self) -> dict[str, dict[str, str]]:
        """Use existing auth create_user without secret argv, logs or shell expansion."""
        accounts = {role: {"username": "pilot_" + role, "password": secrets.token_urlsafe(32), "role": role}
                    for role in ("analyst", "reviewer", "admin")}
        self._secret_values.extend(account["password"] for account in accounts.values())
        code = ("import json,sys; from app.services.auth import create_user; "
                "accounts=json.load(sys.stdin); "
                "[create_user(a['username'],a['password'],a['role']) for a in accounts.values()]")
        self.compose("exec", "-T", "backend", "python", "-c", code, input=json.dumps(accounts))
        self._log("Synthetic analyst/reviewer/admin accounts seeded; passwords not logged")
        return accounts

    def stop_writers(self) -> None:
        self.compose("stop", *WRITERS)

    def __exit__(self, exc_type: Any, exc: Any, traceback: Any) -> bool:
        if exc is not None and self._started:
            self.compose("logs", "--no-color", "--tail", "100", check=False, log_output=True)
        if self._started and not self.keep:
            # Explicit file/project, no global prune and no image deletion.
            cleanup = self.compose("down", "--volumes", "--remove-orphans", check=False)
            failed = cleanup.returncode != 0
            for name in self._workspace_volumes:
                inspected = self._run(["docker", "volume", "inspect", name], check=False)
                if inspected.returncode:
                    continue  # Already removed by compose down.
                labels = json.loads(inspected.stdout)[0].get("Labels") or {}
                if labels.get("com.docker.compose.project") != self.project:
                    self._log("CLEANUP REFUSED: workspace volume ownership label mismatch")
                    failed = True
                    continue
                failed |= self._run(["docker", "volume", "rm", name], check=False).returncode != 0
            if failed:
                self._log("CLEANUP FAILED: rerun project-scoped compose down --volumes")
                if exc is None:
                    raise RuntimeError("Project cleanup failed; see local smoke.log")
            else:
                self._log("Project-scoped cleanup completed")
        if self._entered and self.keep:
            self._log("Kept project by explicit request")
        return False


def smoke(pilot: PilotStack) -> None:
    # Default validation MUST fail: do not install a CA or disable verification.
    try:
        with httpx.Client(base_url=ORIGIN, verify=True, trust_env=False, timeout=10) as untrusted:
            untrusted.get("/healthz")
    except httpx.ConnectError as error:
        if "CERTIFICATE_VERIFY_FAILED" not in str(error):
            raise RuntimeError("Default TLS connection failed for a non-certificate reason") from error
    else:
        raise AssertionError("Pilot CA unexpectedly trusted by default; use a clean host")
    accounts = pilot.seed_accounts()
    with pilot.client() as client:
        for route in ("/healthz", "/api/health", "/api/ready"):
            response = client.get(route)
            assert response.status_code == 200, f"health failed: {route}"
            assert "strict-transport-security" not in response.headers
            assert response.headers.get("x-content-type-options") == "nosniff"
            assert response.headers.get("referrer-policy") == "no-referrer"
            assert response.headers.get("x-frame-options") == "DENY"
            assert "frame-ancestors 'none'" in response.headers.get("content-security-policy", "")
        for route in ("/api/docs", "/api/redoc", "/api/openapi.json"):
            assert client.get(route).status_code == 404, f"production docs exposed: {route}"
        for route in ("/", "/login", "/documents", "/assurance", "/control-monitoring"):
            response = client.get(route)
            assert response.status_code == 200 and "text/html" in response.headers.get("content-type", ""), route
        account = accounts["analyst"]
        credentials = {key: account[key] for key in ("username", "password")}
        assert client.post("/api/documents/auth/login", json=credentials,
                           headers={"Origin": "https://foreign.invalid"}).status_code == 403
        response = client.post("/api/documents/auth/login", json=credentials, headers={"Origin": ORIGIN})
        assert response.status_code == 200, "synthetic login failed"
        cookie = response.headers.get("set-cookie", "").lower()
        assert "secure" in cookie and "httponly" in cookie and "samesite=lax" in cookie
        assert client.get("/api/documents/auth/me").status_code == 200
        for origin in (None, "null", "https://foreign.invalid"):
            headers = {} if origin is None else {"Origin": origin}
            assert client.post("/api/documents/auth/logout", headers=headers).status_code == 403
        assert client.post("/api/documents/auth/logout", headers={"Origin": ORIGIN}).status_code == 200
        assert client.get("/api/documents/auth/me").status_code == 401
    pilot._log("PASS: untrusted TLS fails; scoped CA, health, headers, routes, docs404, secure cookies, Origin CSRF, logout")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--keep", action="store_true", help="Keep only this generated synthetic project for local inspection")
    args = parser.parse_args()
    with PilotStack(keep=args.keep) as pilot:
        print(f"LOCAL synthetic pilot: {pilot.project}; state: {pilot.state}")
        pilot.start()
        smoke(pilot)
        print("PASS: local HTTPS smoke (no machine trust changes); see smoke.log")
        if args.keep:
            print(f"Cleanup: docker compose --project-name {pilot.project} --file deploy/pilot/compose.yml down --volumes")
            print("Set PILOT_ENV_FILE, PILOT_ARCHIVE_DIR, PILOT_BACKUP_KEY_FILE and PILOT_WORKSPACE_VOLUME to this state's paths first.")


if __name__ == "__main__":
    main()
