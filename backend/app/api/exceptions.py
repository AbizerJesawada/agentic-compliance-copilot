"""Exception proposal and independent-review HTTP interface."""
from datetime import date
from typing import Annotated

from fastapi import APIRouter, Depends, Query, HTTPException
from pydantic import BaseModel, ConfigDict, Field, field_validator

from app.api.access import CurrentUser, require_reviewer
from app.services import assurance_store as store
from app.services import exceptions as service
from app.services.assurance_record_store import AssuranceConflictError, AssuranceNotFoundError
from app.services.storage import assurance_record_store

router = APIRouter(prefix="/exceptions", tags=["Exception expiry"])
Text = Annotated[str, Field(min_length=1, max_length=2000)]
Scope = Annotated[str, Field(min_length=1, max_length=300)] | dict[str, str]


class Proposal(BaseModel):
    model_config = ConfigDict(extra="forbid")
    control_key: Annotated[str, Field(min_length=1, max_length=200)]
    scope: Scope
    reason: Text
    compensating_control: Text
    source_document_id: Annotated[str, Field(min_length=1, max_length=100)]
    source_quote: Annotated[str, Field(min_length=1, max_length=20000)]
    valid_from: date
    expires_on: date
    renews_exception_id: Annotated[str, Field(min_length=1, max_length=100)] | None = None

    @field_validator("scope")
    @classmethod
    def exact_scope(cls, value):
        return validate_scope(value)


def validate_scope(value):
    if isinstance(value, str):
        if not value.strip():
            raise ValueError("Scope must not be blank.")
    elif not value or len(value) > 12 or any(not k.strip() or not v.strip() or len(k) > 100 or len(v) > 300 for k, v in value.items()):
        raise ValueError("Scope must be a bounded, nonempty exact mapping.")
    return value


class Decision(BaseModel):
    model_config = ConfigDict(extra="forbid")
    expected_revision: int = Field(ge=1)
    note: Text


def _not_found(error):
    raise HTTPException(404, "Exception not found.") from error


def _conflict(error):
    raise HTTPException(409, "This record changed. Reload before deciding.") from error


@router.get("")
def list_exceptions(user: CurrentUser, limit: int = Query(50, ge=1, le=100), offset: int = Query(0, ge=0)):
    return {"records": [
        service.presentation(record)
        for record in assurance_record_store().list_records(
            "exception", user, limit=limit, offset=offset,
        )
    ]}


@router.post("", status_code=201)
def propose(request: Proposal, user: CurrentUser):
    source = store.document_snapshot(request.source_document_id, request.source_quote)
    try:
        return service.propose(
            assurance_record_store(), user, request.model_dump(mode="json"), source=source,
        )
    except AssuranceNotFoundError as error:
        _not_found(error)


@router.get("/{record_id}")
def get_exception(record_id: str, user: CurrentUser):
    try:
        return service.presentation(
            assurance_record_store().get_record(record_id, "exception", user),
        )
    except AssuranceNotFoundError as error:
        _not_found(error)


def _decision(record_id, request, user, decision):
    try:
        return service.decide(
            assurance_record_store(), record_id, user, decision,
            request.expected_revision, request.note,
        )
    except AssuranceNotFoundError as error:
        _not_found(error)
    except AssuranceConflictError as error:
        _conflict(error)


@router.post("/{record_id}/approve")
def approve(record_id: str, request: Decision, user: Annotated[dict, Depends(require_reviewer)]):
    return _decision(record_id, request, user, "approve")


@router.post("/{record_id}/reject")
def reject(record_id: str, request: Decision, user: Annotated[dict, Depends(require_reviewer)]):
    return _decision(record_id, request, user, "reject")


@router.post("/{record_id}/revoke")
def revoke(record_id: str, request: Decision, user: Annotated[dict, Depends(require_reviewer)]):
    return _decision(record_id, request, user, "revoke")
