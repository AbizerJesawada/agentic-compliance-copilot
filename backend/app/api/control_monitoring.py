import json
from datetime import date, datetime, timezone
from typing import Annotated
from uuid import uuid4

from fastapi import APIRouter, Depends, HTTPException, Query, Response
from pydantic import Field

from app.api.access import require_reviewer
from app.api.change_impact import load_row
from app.api.evidence_investigations import RequestBody, prepare_store, visible_report
from app.core.workspace_store import transaction
from app.services.audit_trail import append_audit
from app.services.control_monitoring import forecast_expiry, monitor_signals, verification_error
from app.services.document_registry import list_documents
from app.services.monitor_jobs import prepare_jobs


router = APIRouter(prefix="/control-monitors", tags=["Control monitoring"])
Reviewer = Annotated[dict, Depends(require_reviewer)]
ReportId = Annotated[str, Field(min_length=1, max_length=100)]


class MonitorRequest(RequestBody):
    investigation_id: ReportId
    impact_id: ReportId | None = None
    max_age_days: int = Field(ge=1, le=3650)
    control_name: str = Field(min_length=3, max_length=160)


class RemediationRequest(RequestBody):
    plan: str = Field(min_length=5, max_length=2000)
    due_on: date


class VerificationRequest(RequestBody):
    investigation_id: ReportId
    note: str = Field(min_length=5, max_length=2000)


class SimulationRequest(RequestBody):
    effective_on: date
    max_age_days: int = Field(ge=1, le=3650)
    retire_document_ids: list[ReportId] = Field(default_factory=list, max_length=8)


def prepare(db):
    prepare_store(db)
    db.execute(
        "CREATE TABLE IF NOT EXISTS control_monitors (id TEXT PRIMARY KEY, control_name TEXT NOT NULL, "
        "baseline_id TEXT NOT NULL UNIQUE, impact_id TEXT, max_age_days INTEGER NOT NULL, "
        "created_at TEXT NOT NULL)"
    )
    db.execute(
        "CREATE TABLE IF NOT EXISTS control_remediations (id TEXT PRIMARY KEY, monitor_id TEXT NOT NULL, "
        "opened_at TEXT NOT NULL, plan TEXT NOT NULL, due_on TEXT NOT NULL, verification_id TEXT UNIQUE, "
        "closed_at TEXT, note TEXT, reviewer TEXT)"
    )
    db.execute("CREATE UNIQUE INDEX IF NOT EXISTS one_open_remediation "
               "ON control_remediations(monitor_id) WHERE closed_at IS NULL")
    db.execute("CREATE INDEX IF NOT EXISTS monitor_remediations "
               "ON control_remediations(monitor_id, opened_at DESC)")


def get_monitor(db, monitor_id):
    row = db.execute("SELECT * FROM control_monitors WHERE id = ?", (monitor_id,)).fetchone()
    if row is None:
        raise HTTPException(404, "Control monitor not found.")
    return dict(row)


def latest_action(db, monitor_id):
    row = db.execute(
        "SELECT * FROM control_remediations WHERE monitor_id = ? ORDER BY opened_at DESC LIMIT 1",
        (monitor_id,),
    ).fetchone()
    return dict(row) if row else None


def active_baseline(db, monitor, user):
    verified = db.execute(
        "SELECT verification_id FROM control_remediations WHERE monitor_id = ? AND closed_at IS NOT NULL "
        "ORDER BY closed_at DESC LIMIT 1", (monitor["id"],),
    ).fetchone()
    return visible_report(db, verified["verification_id"] if verified else monitor["baseline_id"], user)


@router.post("", status_code=201)
def create(request: MonitorRequest, user: Reviewer):
    monitor_id = str(uuid4())
    with transaction() as db:
        prepare(db)
        report = visible_report(db, request.investigation_id, user)
        if report["decision"] is None:
            raise HTTPException(422, "Review the baseline investigation before monitoring it.")
        if request.impact_id:
            load_row(db, request.impact_id, user)
        changed = db.execute(
            "INSERT INTO control_monitors VALUES (?,?,?,?,?,?) ON CONFLICT(baseline_id) DO NOTHING",
            (monitor_id, request.control_name, request.investigation_id, request.impact_id,
             request.max_age_days, datetime.now(timezone.utc).isoformat()),
        )
        if not changed.rowcount:
            raise HTTPException(409, "This investigation already has a monitor.")
        append_audit(db, "monitor.created", user["username"], {"monitor_id": monitor_id})
        return get_monitor(db, monitor_id)


@router.get("")
def list_monitors(user: Reviewer, offset: Annotated[int, Query(ge=0)] = 0,
                  horizon_days: Annotated[int, Query(ge=0, le=365)] = 30):
    registry = {row["id"]: row for row in list_documents()}
    today = datetime.now(timezone.utc).date()
    with transaction() as db:
        prepare(db)
        monitors = [dict(row) for row in db.execute(
            "SELECT * FROM control_monitors ORDER BY created_at DESC, id LIMIT 25 OFFSET ?", (offset,),
        )]
        snapshots = [(monitor, active_baseline(db, monitor, user), latest_action(db, monitor["id"]))
                     for monitor in monitors]
    result = []
    for monitor, baseline, action in snapshots:
        alerts = monitor_signals(baseline, registry, monitor["max_age_days"], today)
        result.append({
            **monitor, "active_baseline_id": baseline["id"], "claim": baseline["claim"],
            "baseline_decision": baseline["decision"],
            "evidence_signals": alerts,
            "forecast": forecast_expiry(baseline, alerts, monitor["max_age_days"], today, horizon_days),
            "remediation": action, "overdue": bool(action and not action["closed_at"]
                                                   and date.fromisoformat(action["due_on"]) < today),
            "cited_sources": cited_sources(baseline),
        })
    return {"monitors": result}


def cited_sources(baseline):
    cited = {row["document_id"] for row in baseline["analysis"]["evidence"]}
    return [{"id": row["id"], "name": row["name"]} for row in baseline["analysis"]["sources"]
            if row["id"] in cited]


@router.post("/{monitor_id}/simulate")
def simulate(monitor_id: str, request: SimulationRequest, user: Reviewer):
    if request.effective_on < datetime.now(timezone.utc).date():
        raise HTTPException(422, "Use a proposed effective date of today or later.")
    with transaction() as db:
        prepare(db)
        monitor = get_monitor(db, monitor_id)
        baseline = active_baseline(db, monitor, user)
    retired = set(request.retire_document_ids)
    if retired - {source["id"] for source in cited_sources(baseline)}:
        raise HTTPException(422, "Only cited evidence can be retired in this simulation.")

    registry = {row["id"]: row for row in list_documents()}
    current = monitor_signals(baseline, registry, monitor["max_age_days"], request.effective_on)
    # Retirements are applied only to an in-memory projection.
    projected = monitor_signals(baseline, {key: row for key, row in registry.items() if key not in retired},
                                request.max_age_days, request.effective_on)
    previous = {(row["document_id"], signal) for row in current for signal in row["signals"]}
    introduced = [
        {**row, "signals": [signal for signal in row["signals"] if (row["document_id"], signal) not in previous]}
        for row in projected
    ]
    return {"mode": "simulation", "baseline_id": baseline["id"], "effective_on": request.effective_on,
            "current_policy": current, "proposed_policy": projected,
            "introduced": [row for row in introduced if row["signals"]]}


@router.get("/alerts")
def list_alerts(user: Reviewer):
    with transaction() as db:
        prepare(db)
        prepare_jobs(db)
        rows = db.execute(
            "SELECT a.*,m.control_name FROM monitor_alerts a JOIN control_monitors m ON m.id=a.monitor_id "
            "WHERE a.resolved IS NULL ORDER BY a.opened DESC,m.id,a.subject,a.kind LIMIT 100"
        )
        scan = db.execute("SELECT due,failures FROM monitor_scan WHERE id=1").fetchone()
        return {"alerts": [dict(row) for row in rows], "next_scan": scan["due"] or None,
                "consecutive_failures": scan["failures"]}


@router.get("/{monitor_id}/audit-package")
def audit_package(monitor_id: str, user: Reviewer, response: Response):
    response.headers["Cache-Control"] = "no-store"
    with transaction() as db:
        prepare(db)
        prepare_jobs(db)
        monitor = get_monitor(db, monitor_id)
        impact = None
        if monitor["impact_id"]:
            impact = dict(load_row(db, monitor["impact_id"], user))
            impact["analysis"] = json.loads(impact.pop("data"))
        return {
            "schema_version": 1,
            "exported_at": datetime.now(timezone.utc).isoformat(),
            "monitor": monitor,
            "regulatory_impact": impact,
            "original_investigation": visible_report(db, monitor["baseline_id"], user),
            "active_investigation": active_baseline(db, monitor, user),
            "remediations": [dict(row) for row in db.execute(
                "SELECT * FROM control_remediations WHERE monitor_id=? ORDER BY opened_at", (monitor_id,),
            )],
            "alerts": [dict(row) for row in db.execute(
                "SELECT * FROM monitor_alerts WHERE monitor_id=? ORDER BY opened,subject,kind", (monitor_id,),
            )],
        }


@router.post("/{monitor_id}/remediation", status_code=201)
def open_remediation(monitor_id: str, request: RemediationRequest, user: Reviewer):
    now = datetime.now(timezone.utc)
    if request.due_on < now.date():
        raise HTTPException(422, "The remediation due date must be today or later.")
    with transaction() as db:
        prepare(db)
        get_monitor(db, monitor_id)
        action = latest_action(db, monitor_id)
        if action and not action["closed_at"]:
            raise HTTPException(409, "This monitor already has an open remediation.")
        action_id = str(uuid4())
        db.execute(
            "INSERT INTO control_remediations (id, monitor_id, opened_at, plan, due_on) VALUES (?,?,?,?,?)",
            (action_id, monitor_id, now.isoformat(), request.plan, request.due_on.isoformat()),
        )
        append_audit(db, "remediation.opened", user["username"], {"monitor_id": monitor_id, "id": action_id})
        return latest_action(db, monitor_id)


@router.post("/{monitor_id}/remediation/{action_id}/verify")
def verify(monitor_id: str, action_id: str, request: VerificationRequest, user: Reviewer):
    registry = {row["id"]: row for row in list_documents()}
    now = datetime.now(timezone.utc)
    with transaction() as db:
        prepare(db)
        monitor = get_monitor(db, monitor_id)
        action = latest_action(db, monitor_id)
        if not action or action["id"] != action_id or action["closed_at"]:
            raise HTTPException(409, "The selected remediation is no longer open.")
        follow_up = visible_report(db, request.investigation_id, user)
        baseline = active_baseline(db, monitor, user)
        error = verification_error(baseline, follow_up, action["opened_at"], registry, monitor["max_age_days"],
                                   now.date())
        if error:
            raise HTTPException(422, error)
        if db.execute("SELECT 1 FROM control_remediations WHERE verification_id = ?",
                      (request.investigation_id,)).fetchone():
            raise HTTPException(409, "This investigation was already used to verify a remediation.")
        db.execute(
            "UPDATE control_remediations SET verification_id=?, closed_at=?, note=?, reviewer=? WHERE id=?",
            (follow_up["id"], now.isoformat(), request.note, user["username"], action["id"]),
        )
        append_audit(db, "remediation.verified", user["username"], {
            "monitor_id": monitor_id, "id": action_id, "investigation_id": follow_up["id"],
        })
        return latest_action(db, monitor_id)
