"""Storage backend selection for the cutover branch.

Only the domains listed here are wired so far. The switch defaults to SQLite and
must remain SQLite until the remaining SQLite-only domains have Postgres
adapters; this module is the single place future domains plug into.
"""

from __future__ import annotations

from app.core.config import settings
from app.services.impact_report_store import (
    PostgresImpactReportStore,
    SQLiteImpactReportStore,
)


def backend() -> str:
    return settings.storage_backend


def postgres_url() -> str:
    return settings.postgres_url


def impact_report_store():
    if backend() == "postgres":
        return PostgresImpactReportStore(postgres_url())
    return SQLiteImpactReportStore()
