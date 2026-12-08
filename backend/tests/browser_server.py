"""Disposable loopback-only backend for real browser session integration tests.

Never points at a user's workspace or calls an external model. Invoked by
Playwright with --real-backend via the environment configuration.
"""
import os
import secrets
import tempfile
from pathlib import Path


def main():
    api_port = int(os.environ.get("COMPLIANCE_E2E_API_PORT", "8019"))
    web_port = int(os.environ.get("COMPLIANCE_E2E_WEB_PORT", "3019"))
    if not 1024 <= api_port <= 65535 or not 1024 <= web_port <= 65535:
        raise ValueError("Browser test ports must be unprivileged TCP ports.")
    root = Path(__file__).resolve().parents[1] / ".browser-tests"
    root.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="session-", dir=root) as directory:
        os.environ.update({
            "COMPLIANCE_DATA_DIR": directory,
            "TOKEN_SECRET": secrets.token_hex(32),
            "COMPLIANCE_ENV": "development",
            "COMPLIANCE_DEMO_ACCOUNTS": "0",
            "COMPLIANCE_CORS_ORIGINS": f"http://127.0.0.1:{web_port}",
            "GOOGLE_API_KEY": "",
            "HF_HUB_OFFLINE": "1",
            "TRANSFORMERS_OFFLINE": "1",
        })
        from app.main import app
        from app.services.auth import create_user
        import uvicorn
        create_user("browser-reviewer", "browser-only-synthetic-password", "reviewer")
        uvicorn.run(app, host="127.0.0.1", port=api_port, log_level="warning")


if __name__ == "__main__":
    main()
