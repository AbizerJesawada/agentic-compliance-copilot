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

BACKEND_ROOT = Path(__file__).resolve().parents[2]


def _flag(name: str, default: bool = False) -> bool:
    value = os.getenv(name)
    if value is None:
        return default
    return value.strip().lower() in {"1", "true", "yes", "on"}


def _int(name: str, default: int) -> int:
    try:
        return int(os.getenv(name, str(default)))
    except ValueError:
        return default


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
