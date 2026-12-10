"""Storage backend selection for the cutover branch.

Only the domains listed here are wired so far. The switch defaults to SQLite and
must remain SQLite until the remaining SQLite-only domains have Postgres
adapters; this module is the single place future domains plug into.
"""

from __future__ import annotations

from app.core.config import settings
from app.services.agent_run_store import PostgresAgentRunStore, SQLiteAgentRunStore
from app.services.assurance_record_store import (
    PostgresAssuranceRecordStore,
    SQLiteAssuranceRecordStore,
)
from app.services.auditor_room_access_store import (
    PostgresAuditorRoomAccessStore,
    SQLiteAuditorRoomAccessStore,
)
from app.services.auditor_room_store import PostgresAuditorRoomStore, SQLiteAuditorRoomStore
from app.services.control_monitoring_store import (
    PostgresControlMonitoringStore,
    SQLiteControlMonitoringStore,
)
from app.services.evidence_investigation_store import (
    PostgresEvidenceInvestigationStore,
    SQLiteEvidenceInvestigationStore,
)
from app.services.impact_report_store import (
    PostgresImpactReportStore,
    SQLiteImpactReportStore,
)
from app.services.obligation_report_store import (
    PostgresObligationReportStore,
    SQLiteObligationReportStore,
)
from app.services.messaging_store import PostgresMessagingStore, SQLiteMessagingStore


def backend() -> str:
    return settings.storage_backend


def postgres_url() -> str:
    return settings.postgres_url


def impact_report_store():
    if backend() == "postgres":
        return PostgresImpactReportStore(postgres_url())
    return SQLiteImpactReportStore()


def obligation_report_store():
    if backend() == "postgres":
        return PostgresObligationReportStore(postgres_url())
    return SQLiteObligationReportStore()


def messaging_store():
    if backend() == "postgres":
        return PostgresMessagingStore(postgres_url())
    return SQLiteMessagingStore()


def agent_run_store():
    if backend() == "postgres":
        return PostgresAgentRunStore(postgres_url())
    return SQLiteAgentRunStore()


def evidence_investigation_store():
    if backend() == "postgres":
        return PostgresEvidenceInvestigationStore(postgres_url())
    return SQLiteEvidenceInvestigationStore()


def control_monitoring_store():
    if backend() == "postgres":
        return PostgresControlMonitoringStore(postgres_url())
    return SQLiteControlMonitoringStore()


def assurance_record_store():
    if backend() == "postgres":
        return PostgresAssuranceRecordStore(postgres_url())
    return SQLiteAssuranceRecordStore()


def auditor_room_access_store():
    if backend() == "postgres":
        return PostgresAuditorRoomAccessStore(postgres_url())
    return SQLiteAuditorRoomAccessStore()


def auditor_room_store():
    if backend() == "postgres":
        return PostgresAuditorRoomStore(postgres_url())
    return SQLiteAuditorRoomStore()
