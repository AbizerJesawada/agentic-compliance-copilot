from datetime import date, datetime, timezone
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Query, Response
from pydantic import Field

from app.api.access import require_reviewer
from app.api.evidence_investigations import RequestBody
from app.services.control_monitoring import forecast_expiry, monitor_signals, verification_error
from app.services.core_review_store import ReviewConflictError, ReviewNotFoundError
from app.services.document_registry import list_documents
from app.services.storage import (
    control_monitoring_store,
    evidence_investigation_store,
    impact_report_store,
)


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


def active_baseline(monitor: dict, user: dict) -> dict:
    baseline_id = control_monitoring_store().active_baseline_id(monitor["id"])
    return evidence_investigation_store().get_investigation(baseline_id, user)


@router.post("", status_code=201)
def create(request: MonitorRequest, user: Reviewer):
    try:
        report = evidence_investigation_store().get_investigation(
            request.investigation_id, user,
        )
    except ReviewNotFoundError as error:
        raise HTTPException(404, "Investigation not found.") from error
    if report["decision"] is None:
        raise HTTPException(422, "Review the baseline investigation before monitoring it.")
    if request.impact_id:
        try:
            impact_report_store().get_report(request.impact_id, user)
        except ReviewNotFoundError as error:
            raise HTTPException(404, "Impact report not found.") from error
    try:
        return control_monitoring_store().create_monitor(
            request.control_name, request.investigation_id, request.impact_id,
            request.max_age_days, user["username"],
        )
    except ReviewConflictError as error:
        raise HTTPException(409, "This investigation already has a monitor.") from error


@router.get("")
def list_monitors(user: Reviewer, offset: Annotated[int, Query(ge=0)] = 0,
                  horizon_days: Annotated[int, Query(ge=0, le=365)] = 30):
    registry = {row["id"]: row for row in list_documents()}
    today = datetime.now(timezone.utc).date()
    store = control_monitoring_store()
    monitors = store.list_monitors(offset=offset, limit=25)
    result = []
    for monitor in monitors:
        baseline = active_baseline(monitor, user)
        action = store.latest_action(monitor["id"])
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
    try:
        monitor = control_monitoring_store().get_monitor(monitor_id)
        baseline = active_baseline(monitor, user)
    except ReviewNotFoundError as error:
        raise HTTPException(404, "Control monitor not found.") from error
    retired = set(request.retire_document_ids)
    if retired - {source["id"] for source in cited_sources(baseline)}:
        raise HTTPException(422, "Only cited evidence can be retired in this simulation.")

    registry = {row["id"]: row for row in list_documents()}
    current = monitor_signals(baseline, registry, monitor["max_age_days"], request.effective_on)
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
    return control_monitoring_store().list_alerts()


@router.get("/{monitor_id}/audit-package")
def audit_package(monitor_id: str, user: Reviewer, response: Response):
    response.headers["Cache-Control"] = "no-store"
    store = control_monitoring_store()
    try:
        monitor = store.get_monitor(monitor_id)
    except ReviewNotFoundError as error:
        raise HTTPException(404, "Control monitor not found.") from error
    impact = None
    if monitor["impact_id"]:
        try:
            impact = impact_report_store().get_report(monitor["impact_id"], user)
        except ReviewNotFoundError as error:
            raise HTTPException(404, "Impact report not found.") from error
    try:
        original = evidence_investigation_store().get_investigation(
            monitor["baseline_id"], user,
        )
    except ReviewNotFoundError as error:
        raise HTTPException(404, "Investigation not found.") from error
    return {
        "schema_version": 1,
        "exported_at": datetime.now(timezone.utc).isoformat(),
        "monitor": monitor,
        "regulatory_impact": impact,
        "original_investigation": original,
        "active_investigation": active_baseline(monitor, user),
        "remediations": store.list_remediations(monitor_id),
        "alerts": store.list_alerts_for_monitor(monitor_id),
    }


@router.post("/{monitor_id}/remediation", status_code=201)
def open_remediation(monitor_id: str, request: RemediationRequest, user: Reviewer):
    now = datetime.now(timezone.utc)
    if request.due_on < now.date():
        raise HTTPException(422, "The remediation due date must be today or later.")
    try:
        control_monitoring_store().get_monitor(monitor_id)
        return control_monitoring_store().open_remediation(
            monitor_id, request.plan, request.due_on, user["username"],
        )
    except ReviewNotFoundError as error:
        raise HTTPException(404, "Control monitor not found.") from error
    except ReviewConflictError as error:
        raise HTTPException(409, "This monitor already has an open remediation.") from error


@router.post("/{monitor_id}/remediation/{action_id}/verify")
def verify(monitor_id: str, action_id: str, request: VerificationRequest, user: Reviewer):
    registry = {row["id"]: row for row in list_documents()}
    now = datetime.now(timezone.utc)
    store = control_monitoring_store()
    try:
        monitor = store.get_monitor(monitor_id)
        action = store.latest_action(monitor_id)
        if not action or action["id"] != action_id or action["closed_at"]:
            raise HTTPException(409, "The selected remediation is no longer open.")
        follow_up = evidence_investigation_store().get_investigation(
            request.investigation_id, user,
        )
        baseline = active_baseline(monitor, user)
        error = verification_error(baseline, follow_up, action["opened_at"], registry,
                                   monitor["max_age_days"], now.date())
        if error:
            raise HTTPException(422, error)
        return store.verify_remediation(
            monitor_id, action_id, follow_up["id"], request.note, user["username"],
        )
    except ReviewNotFoundError as error:
        raise HTTPException(404, "Control monitor or investigation not found.") from error
    except ReviewConflictError as error:
        raise HTTPException(409, str(error)) from error
