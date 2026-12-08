"""Exception proposal and independent-review HTTP interface."""
from datetime import date
from typing import Annotated

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel, ConfigDict, Field, field_validator

from app.api.access import CurrentUser, require_reviewer
from app.core.workspace_store import transaction
from app.services import assurance_store as store
from app.services import exceptions as service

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


@router.get("")
def list_exceptions(user: CurrentUser, limit: int = Query(50, ge=1, le=100), offset: int = Query(0, ge=0)):
    with transaction() as db:
        return {"records": [service.presentation(r) for r in store.list_records(db, "exception", user, limit=limit, offset=offset)]}


@router.post("", status_code=201)
def propose(request: Proposal, user: CurrentUser):
    # Registry reads acquire their own transaction; snapshot before the write lock.
    source = store.document_snapshot(request.source_document_id, request.source_quote)
    with transaction() as db:
        return service.propose(db, user, request.model_dump(mode="json"), source=source)


@router.get("/{record_id}")
def get_exception(record_id: str, user: CurrentUser):
    with transaction() as db:
        return service.presentation(store.get_record(db, record_id, "exception", user))


def _decision(record_id, request, user, decision):
    with transaction() as db:
        return service.decide(db, record_id, user, decision, request.expected_revision, request.note)


@router.post("/{record_id}/approve")
def approve(record_id: str, request: Decision, user: Annotated[dict, Depends(require_reviewer)]):
    return _decision(record_id, request, user, "approve")


@router.post("/{record_id}/reject")
def reject(record_id: str, request: Decision, user: Annotated[dict, Depends(require_reviewer)]):
    return _decision(record_id, request, user, "reject")


@router.post("/{record_id}/revoke")
def revoke(record_id: str, request: Decision, user: Annotated[dict, Depends(require_reviewer)]):
    return _decision(record_id, request, user, "revoke")
