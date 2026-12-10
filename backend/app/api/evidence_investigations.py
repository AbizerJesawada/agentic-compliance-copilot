import json
import sqlite3
from datetime import date
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field

from app.api.access import CurrentUser, limit_workflow, require_reviewer
from app.api.change_impact import DocumentId, read_document
from app.services.change_impact import ImpactLimit
from app.services.core_review_store import ReviewConflictError, ReviewNotFoundError
from app.services.document_registry import list_documents
from app.services.evidence_investigation import investigate
from app.services.evidence_investigation_store import SQLiteEvidenceInvestigationStore
from app.services.investigation_models import LocalModel, Provider
from app.services.storage import evidence_investigation_store


router = APIRouter(prefix="/evidence-investigations", tags=["Evidence investigations"])


class RequestBody(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class EvidenceSource(RequestBody):
    document_id: DocumentId
    observed_on: date | None = None
    applicability: Literal["unclassified", "applicable", "excluded", "unconfirmed"] = "unclassified"


class InvestigationRequest(RequestBody):
    claim: str = Field(min_length=12, max_length=700)
    period_start: date
    period_end: date
    sources: list[EvidenceSource] = Field(min_length=1, max_length=8)
    use_model: bool = False
    verify_polar: bool = False
    provider: Provider = "gemini"
    local_model: LocalModel = "qwen3.5:4b"
    adaptive_plan: bool = False


class Disposition(RequestBody):
    decision: Literal["supported", "contradicted", "more_evidence_needed"]
    note: str = Field(min_length=1, max_length=2000)


def prepare_store(db):
    """Compatibility helper for SQLite-only control-monitoring queries."""
    SQLiteEvidenceInvestigationStore._ensure(db)


def visible_report(db, investigation_id, user):
    db.row_factory = sqlite3.Row
    prepare_store(db)
    row = db.execute(
        "SELECT * FROM evidence_investigations WHERE id = ?", (investigation_id,),
    ).fetchone()
    if row is None or (row["owner"] != user["username"] and user["role"] not in {"reviewer", "admin"}):
        raise HTTPException(404, "Investigation not found.")
    report = dict(row)
    report["analysis"] = json.loads(report.pop("data"))
    return report


@router.post("", status_code=201, dependencies=[Depends(limit_workflow("investigation", 30))])
def create_investigation(request: InvestigationRequest, user: CurrentUser):
    ids = [source.document_id for source in request.sources]
    if request.period_start > request.period_end or len(set(ids)) != len(ids):
        raise HTTPException(422, "Choose an ordered review period and distinct evidence documents.")
    registry = {item["id"]: item for item in list_documents()}
    if any(document_id not in registry for document_id in ids):
        raise HTTPException(404, "A selected evidence document was not found.")
    try:
        documents = [
            {**read_document(registry[source.document_id]), "observed_on": source.observed_on,
             "applicability": source.applicability}
            for source in request.sources
        ]
    except (ImpactLimit, UnicodeError) as error:
        raise HTTPException(422, str(error)) from error
    if any(not document["text"].strip() for document in documents):
        raise HTTPException(422, "Each evidence document must contain extracted text.")

    analysis = investigate(request.claim, documents, request.period_start, request.period_end,
                           use_model=request.use_model, verify_polar=request.verify_polar,
                           provider=request.provider, local_model=request.local_model,
                           adaptive_plan=request.adaptive_plan)
    return evidence_investigation_store().create_investigation(
        user["username"], request.claim, analysis, ids,
    )


@router.get("")
def list_investigations(user: CurrentUser):
    return {"investigations": evidence_investigation_store().list_investigations(user)}


@router.get("/{investigation_id}")
def get_investigation(investigation_id: str, user: CurrentUser):
    try:
        return evidence_investigation_store().get_investigation(investigation_id, user)
    except ReviewNotFoundError as error:
        raise HTTPException(404, "Investigation not found.") from error


@router.get("/{investigation_id}/export")
def export_investigation(investigation_id: str, user: CurrentUser):
    report = get_investigation(investigation_id, user)
    return JSONResponse(report, headers={
        "Content-Disposition": f'attachment; filename="investigation-{report["id"]}.json"',
        "Cache-Control": "no-store",
    })


@router.post("/{investigation_id}/review")
def dispose(request: Disposition, investigation_id: str, user: Annotated[dict, Depends(require_reviewer)]):
    try:
        return evidence_investigation_store().review_investigation(
            investigation_id, request.decision, user["username"], request.note,
        )
    except ReviewNotFoundError as error:
        raise HTTPException(404, "Investigation not found.") from error
    except ReviewConflictError as error:
        raise HTTPException(409, "This investigation already has a reviewer decision.") from error
