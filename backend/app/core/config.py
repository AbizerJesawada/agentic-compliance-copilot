"""Typed runtime configuration for the compliance workspace.

Configuration is read once at import time. Tests can still patch the small
number of module-level path constants that existed before this module, but new
code should depend on :data:`settings` instead of reading ``os.environ``.
"""

from __future__ import annotations

import os
import secrets
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import urlsplit

from dotenv import load_dotenv

BACKEND_ROOT = Path(__file__).resolve().parents[2]
# Load before any Settings default factories run; explicit environment wins.
load_dotenv(BACKEND_ROOT / ".env", override=False)


def _flag(name: str, default: bool = False) -> bool:
    value = os.getenv(name)
    if value is None:
        return default
    return value.strip().lower() in {"1", "true", "yes", "on"}


def _int(name: str, default: int) -> int:
    try:
        return int(os.getenv(name, str(default)))
    except ValueError as error:
        raise ValueError(f"{name} must be an integer") from error


def _path(name: str, default: Path) -> Path:
    value = os.getenv(name)
    return Path(value).expanduser().resolve() if value else default


@dataclass(frozen=True)
class Settings:
    environment: str = field(default_factory=lambda: os.getenv("COMPLIANCE_ENV", "development"))
    data_dir: Path = field(default_factory=lambda: _path("COMPLIANCE_DATA_DIR", BACKEND_ROOT / "workspace_data"))
    token_secret: str = field(default_factory=lambda: os.getenv("TOKEN_SECRET", ""))
    token_ttl_hours: int = field(default_factory=lambda: _int("TOKEN_TTL_HOURS", 24))
    demo_accounts: bool = field(default_factory=lambda: _flag("COMPLIANCE_DEMO_ACCOUNTS"))
    cors_origins: tuple[str, ...] = field(default_factory=lambda: tuple(
        origin.strip()
        for origin in os.getenv(
            "COMPLIANCE_CORS_ORIGINS",
            "http://localhost:3000,http://127.0.0.1:3000",
        ).split(",")
        if origin.strip()
    ))
    max_upload_bytes: int = field(default_factory=lambda: _int("COMPLIANCE_MAX_UPLOAD_BYTES", 10 * 1024 * 1024))
    gemini_model: str = field(default_factory=lambda: os.getenv("GEMINI_MODEL", "gemini-3.1-flash-lite"))
    ollama_base_url: str = field(default_factory=lambda: os.getenv("OLLAMA_BASE_URL", "http://127.0.0.1:11434"))
    retrieval_rerank: bool = field(default_factory=lambda: _flag("COMPLIANCE_RERANK", False))
    rerank_model: str = field(default_factory=lambda: os.getenv("COMPLIANCE_RERANK_MODEL", "cross-encoder/ms-marco-MiniLM-L-6-v2"))
    nli_model: str = field(default_factory=lambda: os.getenv("COMPLIANCE_NLI_MODEL", "cross-encoder/nli-deberta-v3-xsmall"))
    nli_enabled: bool = field(default_factory=lambda: _flag("COMPLIANCE_NLI", False))
    nli_backend: str = field(default_factory=lambda: os.getenv("COMPLIANCE_NLI_BACKEND", "auto").strip().lower())
    nli_trained_model: Path = field(default_factory=lambda: _path(
        "COMPLIANCE_NLI_TRAINED_MODEL", BACKEND_ROOT / "models" / "contract_nli_nli.joblib",
    ))
    learned_rerank: bool = field(default_factory=lambda: _flag("COMPLIANCE_LEARNED_RERANK", False))
    learned_rerank_model: Path = field(default_factory=lambda: _path(
        "COMPLIANCE_LEARNED_RERANK_MODEL", BACKEND_ROOT / "models" / "contract_nli_reranker.joblib",
    ))
    log_level: str = field(default_factory=lambda: os.getenv("COMPLIANCE_LOG_LEVEL", "INFO"))
    monitor_interval_seconds: int = field(default_factory=lambda: _int("COMPLIANCE_MONITOR_INTERVAL", 300))
    max_conversation_messages: int = field(default_factory=lambda: _int("COMPLIANCE_MAX_CONVERSATION_MESSAGES", 200))
    identity_backend: str = field(default_factory=lambda: os.getenv("COMPLIANCE_IDENTITY_BACKEND", "sqlite").strip().lower())
    storage_backend: str = field(default_factory=lambda: os.getenv("COMPLIANCE_STORAGE_BACKEND", "sqlite").strip().lower())
    postgres_url: str = field(default_factory=lambda: os.getenv("COMPLIANCE_POSTGRES_URL", "").strip())
    rate_limit_backend: str = field(default_factory=lambda: os.getenv("COMPLIANCE_RATE_LIMIT_BACKEND", "sqlite").strip().lower())
    redis_url: str = field(default_factory=lambda: os.getenv("COMPLIANCE_REDIS_URL", "").strip())
    s3_endpoint: str = field(default_factory=lambda: os.getenv("COMPLIANCE_S3_ENDPOINT", "").strip())
    s3_access_key: str = field(default_factory=lambda: os.getenv("COMPLIANCE_S3_ACCESS_KEY", "").strip())
    s3_secret_key: str = field(default_factory=lambda: os.getenv("COMPLIANCE_S3_SECRET_KEY", "").strip())
    s3_bucket: str = field(default_factory=lambda: os.getenv("COMPLIANCE_S3_BUCKET", "").strip())

    def __post_init__(self) -> None:
        if self.environment not in {"development", "test", "staging", "production"}:
            raise ValueError("COMPLIANCE_ENV must be development, test, staging, or production")
        limits = {
            "TOKEN_TTL_HOURS": (self.token_ttl_hours, 1, 168),
            "COMPLIANCE_MAX_UPLOAD_BYTES": (self.max_upload_bytes, 1, 100 * 1024 * 1024),
            "COMPLIANCE_MONITOR_INTERVAL": (self.monitor_interval_seconds, 1, 86400),
            "COMPLIANCE_MAX_CONVERSATION_MESSAGES": (self.max_conversation_messages, 1, 10000),
        }
        for name, (value, minimum, maximum) in limits.items():
            if not minimum <= value <= maximum:
                raise ValueError(f"{name} must be between {minimum} and {maximum}")
        if self.identity_backend not in {"sqlite", "postgres"}:
            raise ValueError("COMPLIANCE_IDENTITY_BACKEND must be sqlite or postgres")
        if self.identity_backend == "postgres" and not self.postgres_url:
            raise ValueError("COMPLIANCE_POSTGRES_URL is required when the Postgres identity backend is selected")
        if self.storage_backend not in {"sqlite", "postgres"}:
            raise ValueError("COMPLIANCE_STORAGE_BACKEND must be sqlite or postgres")
        if self.storage_backend == "postgres" and not self.postgres_url:
            raise ValueError("COMPLIANCE_POSTGRES_URL is required when the Postgres storage backend is selected")
        if self.rate_limit_backend not in {"sqlite", "redis"}:
            raise ValueError("COMPLIANCE_RATE_LIMIT_BACKEND must be sqlite or redis")
        if self.rate_limit_backend == "redis" and not self.redis_url:
            raise ValueError("COMPLIANCE_REDIS_URL is required when the Redis rate-limit backend is selected")
        if not self.cors_origins or any(
            urlsplit(origin).scheme not in {"http", "https"}
            or not urlsplit(origin).netloc
            or urlsplit(origin).path not in {"", "/"}
            or urlsplit(origin).query or urlsplit(origin).fragment
            or "*" in origin or "@" in origin
            for origin in self.cors_origins
        ):
            raise ValueError("COMPLIANCE_CORS_ORIGINS must contain explicit HTTP(S) origins")
        if self.secure_cookies:
            if len(self.token_secret) < 32 or self.token_secret.startswith("replace-with-"):
                raise ValueError("Production/staging requires TOKEN_SECRET of at least 32 characters")
            if self.demo_accounts:
                raise ValueError("Demo accounts must be disabled in production/staging")
            if any(not origin.startswith("https://") for origin in self.cors_origins):
                raise ValueError("Production/staging browser origins must use HTTPS")

    @property
    def secure_cookies(self) -> bool:
        return self.environment in {"production", "staging"}

    @property
    def upload_dir(self) -> Path:
        return self.data_dir / "uploads"

    @property
    def extracted_text_dir(self) -> Path:
        return self.data_dir / "extracted_text"

    @property
    def chunks_dir(self) -> Path:
        return self.data_dir / "chunks"

    @property
    def chroma_dir(self) -> Path:
        return self.data_dir / "chroma_db"

    @property
    def database_path(self) -> Path:
        return self.data_dir / "state.sqlite3"

    @property
    def users_file(self) -> Path:
        return self.data_dir / "users.json"

    @property
    def evaluation_dir(self) -> Path:
        return self.data_dir / "evaluation_reports"

    def resolved_token_secret(self) -> str:
        configured = self.token_secret
        if len(configured) >= 32 and not configured.startswith("replace-with-"):
            return configured
        # An ephemeral key is safer than a shared default, but sessions do not
        # survive a restart. Production deployments must set TOKEN_SECRET.
        return secrets.token_hex(32)


settings = Settings()
