"""Fail-closed readiness checks before enabling the Postgres cutover switch."""

from __future__ import annotations

from app.core.config import settings


def readiness_report(config=settings) -> dict:
    postgres = config.storage_backend == "postgres"
    checks = {
        "storage_backend": config.storage_backend in {"sqlite", "postgres"},
        "postgres_url": bool(config.postgres_url) if postgres else True,
        "identity_postgres": (config.identity_backend == "postgres") if postgres else True,
        "rate_limit_redis": (config.rate_limit_backend == "redis") if postgres else True,
        "redis_url": bool(config.redis_url) if postgres else True,
        "object_storage": all([
            config.s3_endpoint, config.s3_access_key,
            config.s3_secret_key, config.s3_bucket,
        ]) if postgres else True,
    }
    return {"ready": all(checks.values()), "checks": checks}


def assert_ready(config=settings) -> None:
    report = readiness_report(config)
    if not report["ready"]:
        failed = ", ".join(name for name, ok in report["checks"].items() if not ok)
        raise RuntimeError(f"Postgres cutover is not ready: {failed}")
