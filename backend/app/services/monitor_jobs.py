"""Persist the scan schedule and reviewer alerts through the storage switch."""

from datetime import datetime, timedelta, timezone
from uuid import uuid4

from app.api.control_monitoring import active_baseline
from app.services.control_monitoring import monitor_signals
from app.services.document_registry import list_documents
from app.services.storage import control_monitoring_store


def scan_due(interval_seconds: int = 300) -> bool:
    now = datetime.now(timezone.utc)
    lease = uuid4().hex
    store = control_monitoring_store()
    if not store.claim_scan(lease, now + timedelta(minutes=10), now):
        return False

    try:
        snapshots = []
        for monitor in store.scan_monitors():
            snapshots.append((
                monitor,
                active_baseline(monitor, {"role": "admin", "username": ""}),
                store.latest_action(monitor["id"]),
            ))
        registry = {row["id"]: row for row in list_documents()}
        alerts = set()
        for monitor, baseline, action in snapshots:
            for finding in monitor_signals(baseline, registry, monitor["max_age_days"], now.date()):
                alerts.update((monitor["id"], finding["document_id"], kind) for kind in finding["signals"])
            if action and not action["closed_at"] and action["due_on"] < now.date().isoformat():
                alerts.add((monitor["id"], action["id"], "remediation_overdue"))
            if monitor["impact_status"] in {"pending_review", "changes_requested"}:
                alerts.add((monitor["id"], monitor["impact_id"], "regulatory_review_pending"))
        return store.complete_scan(
            lease, now + timedelta(seconds=interval_seconds), alerts,
        )
    except Exception:
        store.fail_scan(lease, now + timedelta(seconds=60))
        raise
