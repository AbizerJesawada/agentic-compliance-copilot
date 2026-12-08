"""Human-approved vendor commitments and deterministic dated evidence checks."""
from __future__ import annotations

from datetime import date, datetime, timezone
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, ConfigDict, Field, model_validator

from app.api.access import CurrentUser, limit_workflow, require_reviewer
from app.core.workspace_store import transaction
from app.services.assurance_store import create_record, document_snapshot, get_record, list_records, revise_record, utcnow
from app.services.vendor_promises import evaluate

router = APIRouter(prefix="/vendor-promises", tags=["Vendor promises"])
Reviewer = Annotated[dict, Depends(require_reviewer)]


class RequestBody(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class PromiseRequest(RequestBody):
    vendor_name: str = Field(min_length=2, max_length=160)
    title: str = Field(min_length=5, max_length=300)
    scope: str = Field(min_length=3, max_length=300)
    metric: Literal["response_hours", "resolution_hours", "delivery_date"]
    threshold_hours: float | None = Field(default=None, gt=0, le=8760, allow_inf_nan=False)
    due_at: datetime | None = None
    contract_document_id: str = Field(min_length=1, max_length=100)
    contract_quote: str = Field(min_length=10, max_length=10000)

    @model_validator(mode="after")
    def valid_metric(self):
        if self.metric == "delivery_date":
            if self.due_at is None or self.due_at.tzinfo is None or self.due_at.utcoffset() is None:
                raise ValueError("Delivery commitments require due_at with a timezone.")
            if self.threshold_hours is not None:
                raise ValueError("Delivery commitments cannot also specify threshold_hours.")
        elif self.threshold_hours is None or self.due_at is not None:
            raise ValueError("Response/resolution commitments require threshold_hours and no due_at.")
        return self


class ReviewRequest(RequestBody):
    decision: Literal["approved", "rejected"]
    note: str = Field(min_length=5, max_length=2000)
    expected_revision: int = Field(ge=1)


class EvaluateRequest(RequestBody):
    evidence_document_id: str = Field(min_length=1, max_length=100)
    period_start: date
    period_end: date


@router.get("")
def list_promises(user: CurrentUser):
    with transaction() as db:
        return {"records": list_records(db, "vendor_promise", user)}


@router.post("", status_code=201, dependencies=[Depends(limit_workflow("vendor_promise_create", 20))])
def create_promise(request: PromiseRequest, user: CurrentUser):
    source = document_snapshot(request.contract_document_id, request.contract_quote, max_chars=10000)
    data = {"vendor_name": request.vendor_name, "title": request.title, "scope": request.scope,
            "metric": request.metric, "threshold_hours": request.threshold_hours,
            "due_at": request.due_at.astimezone(timezone.utc).isoformat() if request.due_at else None,
            "contract_source": source, "status": "pending_review", "reviewer": None,
            "reviewed_at": None, "note": None, "interpretation": "human_encoded_not_automatically_entailed"}
    with transaction() as db:
        return create_record(db, "vendor_promise", user["username"], data, "vendor_promise.proposed")


@router.get("/evaluations")
def list_evaluations(user: CurrentUser):
    with transaction() as db:
        return {"records": list_records(db, "vendor_evaluation", user)}


@router.get("/evaluations/{report_id}")
def get_evaluation(report_id: str, user: CurrentUser):
    with transaction() as db:
        return get_record(db, report_id, "vendor_evaluation", user)


@router.get("/{promise_id}")
def get_promise(promise_id: str, user: CurrentUser):
    with transaction() as db:
        return get_record(db, promise_id, "vendor_promise", user)


@router.post("/{promise_id}/review")
def review_promise(promise_id: str, request: ReviewRequest, user: Reviewer):
    with transaction() as db:
        record = get_record(db, promise_id, "vendor_promise", user)
        if record["owner"] == user["username"]:
            raise HTTPException(403, "A different reviewer must decide the encoded vendor promise.")
        if record["data"]["status"] != "pending_review":
            raise HTTPException(409, "This vendor promise already has a decision.")
        data = {**record["data"], "status": request.decision, "reviewer": user["username"],
                "reviewed_at": utcnow(), "note": request.note}
        return revise_record(db, promise_id, "vendor_promise", user, data,
                             "vendor_promise." + request.decision, expected_revision=request.expected_revision)


@router.post("/{promise_id}/evaluate", status_code=201, dependencies=[Depends(limit_workflow("vendor_evaluate", 20))])
def evaluate_promise(promise_id: str, request: EvaluateRequest, user: CurrentUser):
    with transaction() as db:
        promise = get_record(db, promise_id, "vendor_promise", user)
    report = evaluate(promise, request.evidence_document_id, request.period_start, request.period_end)
    with transaction() as db:
        current = get_record(db, promise_id, "vendor_promise", user)
        if current["revision"] != promise["revision"] or current["data"]["status"] != "approved":
            raise HTTPException(409, "The commitment changed during evaluation; retry with its current revision.")
        return create_record(db, "vendor_evaluation", user["username"], report, "vendor_promise.evaluated")
