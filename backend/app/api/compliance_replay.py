"""Immutable historical reports and explicit effective policy versions."""
from datetime import date, datetime
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, ConfigDict, Field, field_validator

from app.api.access import CurrentUser, require_reviewer
from app.api.exceptions import Scope, validate_scope
from app.services import assurance_store as store
from app.services import compliance_replay as service
from app.services.assurance_record_store import AssuranceNotFoundError
from app.services.storage import assurance_record_store

router = APIRouter(prefix="/compliance-replay", tags=["Historical compliance replay"])


class PolicyRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    document_id: str = Field(min_length=1, max_length=100)
    document_version: int = Field(ge=1)
    series_key: str = Field(min_length=1, max_length=200)
    scope: Scope
    valid_from: date
    valid_until: date | None = None

    @field_validator("scope")
    @classmethod
    def scope_is_exact(cls, value):
        return validate_scope(value)


class ReplayRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    as_of: date
    scope: Scope
    known_at: datetime | None = None

    @field_validator("scope")
    @classmethod
    def scope_is_exact(cls, value):
        return validate_scope(value)

    @field_validator("known_at")
    @classmethod
    def aware_cutoff(cls, value):
        if value is not None and (value.tzinfo is None or value.utcoffset() is None):
            raise ValueError("known_at must include a UTC offset.")
        return value


@router.get("/policies")
def list_policies(user: Annotated[dict, Depends(require_reviewer)], limit: int = Query(50, ge=1, le=100), offset: int = Query(0, ge=0)):
    return {"records": assurance_record_store().list_records(
        "policy_timeline", user, limit=limit, offset=offset,
    )}


@router.post("/policies", status_code=201)
def register_policy(request: PolicyRequest, user: Annotated[dict, Depends(require_reviewer)]):
    source = store.document_snapshot(request.document_id, max_chars=120000)
    try:
        return service.register_policy(
            assurance_record_store(), user, request.model_dump(mode="json"), source=source,
        )
    except AssuranceNotFoundError as error:
        raise HTTPException(404, "Record not found.") from error


@router.get("")
def list_reports(user: CurrentUser, limit: int = Query(50, ge=1, le=100), offset: int = Query(0, ge=0)):
    return {"records": assurance_record_store().list_records(
        "replay_report", user, limit=limit, offset=offset,
    )}


@router.post("", status_code=201)
def create_report(request: ReplayRequest, user: CurrentUser):
    return service.replay(
        assurance_record_store(), user, as_of=request.as_of, scope=request.scope,
        known_at=request.known_at,
    )


@router.get("/{record_id}")
def get_report(record_id: str, user: CurrentUser):
    try:
        return assurance_record_store().get_record(record_id, "replay_report", user)
    except AssuranceNotFoundError as error:
        raise HTTPException(404, "Replay report not found.") from error
