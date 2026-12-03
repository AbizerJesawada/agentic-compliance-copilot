"""Persist the scan schedule and reviewer alerts in the workspace database."""

from datetime import datetime, timedelta, timezone
from uuid import uuid4

from app.core.workspace_store import transaction
from app.services.control_monitoring import monitor_signals
from app.services.document_registry import list_documents


def prepare_jobs(db):
    db.execute("CREATE TABLE IF NOT EXISTS monitor_scan (id INTEGER PRIMARY KEY CHECK(id=1), "
               "due TEXT NOT NULL, lease TEXT, lease_until TEXT, failures INTEGER NOT NULL DEFAULT 0)")
    db.execute("INSERT OR IGNORE INTO monitor_scan(id,due) VALUES (1,'')")
    db.execute("CREATE TABLE IF NOT EXISTS monitor_alerts (monitor_id TEXT NOT NULL, subject TEXT NOT NULL, "
               "kind TEXT NOT NULL, opened TEXT NOT NULL, resolved TEXT, PRIMARY KEY(monitor_id,subject,kind))")


def scan_due(interval_seconds: int = 300) -> bool:
    from app.api.change_impact import ensure_reports_table
    from app.api.control_monitoring import active_baseline, latest_action, prepare

    now = datetime.now(timezone.utc)
    lease = uuid4().hex
    with transaction() as db:
        prepare_jobs(db)
        acquired = db.execute(
            "UPDATE monitor_scan SET lease=?, lease_until=? WHERE id=1 AND due<=? "
            "AND (lease_until IS NULL OR lease_until<=?)",
            (lease, (now + timedelta(minutes=10)).isoformat(), now.isoformat(), now.isoformat()),
        ).rowcount
    if not acquired:
        return False

    try:
        with transaction() as db:
            prepare(db)
            ensure_reports_table(db)
            snapshots = [(row, active_baseline(db, row, {"role": "admin", "username": ""}),
                          latest_action(db, row["id"])) for row in db.execute(
                "SELECT m.*,i.status AS impact_status FROM control_monitors m "
                "LEFT JOIN impact_reports i ON i.id=m.impact_id"
            )]
        registry = {row["id"]: row for row in list_documents()}
        alerts = set()
        for monitor, baseline, action in snapshots:
            for finding in monitor_signals(baseline, registry, monitor["max_age_days"], now.date()):
                alerts.update((monitor["id"], finding["document_id"], kind) for kind in finding["signals"])
            if action and not action["closed_at"] and action["due_on"] < now.date().isoformat():
                alerts.add((monitor["id"], action["id"], "remediation_overdue"))
            if monitor["impact_status"] in {"pending_review", "changes_requested"}:
                alerts.add((monitor["id"], monitor["impact_id"], "regulatory_review_pending"))
        with transaction() as db:
            changed = db.execute(
                "UPDATE monitor_scan SET due=?, lease=NULL, lease_until=NULL, failures=0 WHERE id=1 AND lease=?",
                ((datetime.now(timezone.utc) + timedelta(seconds=interval_seconds)).isoformat(), lease),
            ).rowcount
            if not changed:
                return False
            active = {tuple(row) for row in db.execute(
                "SELECT monitor_id,subject,kind FROM monitor_alerts WHERE resolved IS NULL"
            )}
            db.executemany(
                "INSERT INTO monitor_alerts VALUES (?,?,?,?,NULL) ON CONFLICT(monitor_id,subject,kind) "
                "DO UPDATE SET opened=excluded.opened,resolved=NULL", [(*key, now.isoformat()) for key in alerts - active],
            )
            db.executemany(
                "UPDATE monitor_alerts SET resolved=? WHERE monitor_id=? AND subject=? AND kind=?",
                [(now.isoformat(), *key) for key in active - alerts],
            )
        return True
    except Exception:
        with transaction() as db:
            db.execute("UPDATE monitor_scan SET due=?, lease=NULL, lease_until=NULL, failures=failures+1 "
                       "WHERE id=1 AND lease=?",
                       ((datetime.now(timezone.utc) + timedelta(seconds=60)).isoformat(), lease))
        raise
