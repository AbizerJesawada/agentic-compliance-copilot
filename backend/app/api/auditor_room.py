"""Authenticated draft/review workflow and isolated anonymous bearer access."""
import hashlib
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field

from app.api.access import CurrentUser, limit_workflow
from app.core.workflow_limits import workflow_limiter
from app.services import auditor_room as service

router = APIRouter(prefix="/auditor-room", tags=["Auditor room"])
PUBLIC_HEADERS = {"Cache-Control": "no-store", "Referrer-Policy": "no-referrer",
                  "X-Content-Type-Options": "nosniff", "X-Robots-Tag": "noindex"}


class StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid")


class SelectedExcerpt(StrictModel):
    document_id: str = Field(min_length=1, max_length=100)
    quote: str = Field(min_length=1, max_length=20000)
    redactions: list[Annotated[str, Field(min_length=1, max_length=20000)]] = Field(default_factory=list, max_length=100)
    suggest_emails: bool = False


class DraftRequest(StrictModel):
    items: list[SelectedExcerpt] = Field(min_length=1, max_length=8)


class RevisionRequest(StrictModel):
    expected_revision: int = Field(ge=1, strict=True)
    note: str = Field(min_length=1, max_length=2000)


class PublishRequest(RevisionRequest):
    expires_in_hours: int = Field(default=24, ge=1, le=168, strict=True)
    max_views: int = Field(default=100, ge=1, le=1000, strict=True)


# Register the fixed public prefix before any /{room_id} route. No current_user!
@router.get("/public/{room_id}")
def public_room(room_id: str, request: Request):
    try:
        ip = request.client.host if request.client else "unknown"
        retry, _ = workflow_limiter.reserve([
            (hashlib.sha256(ip.encode()).hexdigest(), "auditor_public_ip", 60),
            (hashlib.sha256(room_id.encode()).hexdigest(), "auditor_public_room", 120),
        ])
        if retry:
            raise HTTPException(429, "Room access rate limit reached.", headers={"Retry-After": str(retry)})
        authorization = request.headers.get("authorization", "")
        scheme, _, token = authorization.partition(" ")
        if scheme.lower() != "bearer" or not 1 <= len(token) <= 256 or len(room_id) > 100:
            raise HTTPException(404, "Auditor room not found.")
        return JSONResponse(service.public_view(room_id, token), headers=PUBLIC_HEADERS)
    except HTTPException as error:
        return JSONResponse({"detail": error.detail}, status_code=error.status_code,
                            headers={**(error.headers or {}), **PUBLIC_HEADERS})


@router.get("")
def list_rooms(user: CurrentUser):
    return {"records": service.list_rooms(user)}


@router.post("", status_code=201, dependencies=[Depends(limit_workflow("auditor_room_draft", 30))])
def create_draft(request: DraftRequest, user: CurrentUser):
    return service.create_draft([item.model_dump() for item in request.items], user)


@router.get("/{room_id}")
def get_room(room_id: str, user: CurrentUser):
    return service.get_room(room_id, user)


@router.post("/{room_id}/publish", dependencies=[Depends(limit_workflow("auditor_room_publish", 30))])
def publish_room(room_id: str, request: PublishRequest, user: CurrentUser):
    return JSONResponse(service.publish(room_id, user, **request.model_dump()), headers=PUBLIC_HEADERS)


@router.post("/{room_id}/revoke", dependencies=[Depends(limit_workflow("auditor_room_revoke", 30))])
def revoke_room(room_id: str, request: RevisionRequest, user: CurrentUser):
    return service.revoke(room_id, user, **request.model_dump())
