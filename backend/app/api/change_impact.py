from pathlib import Path
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from app.api.access import CurrentUser, limit_workflow, require_reviewer
from app.services.change_impact import MAX_BYTES, ImpactLimit, analyze
from app.services.core_review_store import ReviewConflictError, ReviewNotFoundError
from app.services.document_registry import list_documents
from app.services.impact_report_store import SQLiteImpactReportStore
from app.services.storage import impact_report_store


router = APIRouter(prefix="/change-impact", tags=["Change impact"])
DocumentId = Annotated[str, Field(min_length=1, max_length=100)]


class AnalysisRequest(BaseModel):
    before_id: DocumentId
    after_id: DocumentId
    policy_ids: list[DocumentId] = Field(min_length=1, max_length=8)


class ReviewRequest(BaseModel):
    decision: Literal["reviewed", "changes_requested"]
    note: str = Field(min_length=1, max_length=2000)


def ensure_reports_table(db) -> None:
    """Compatibility helper for SQLite-only control-monitoring queries."""
    SQLiteImpactReportStore._ensure(db)


def load_row(db, report_id: str, user: dict):
    ensure_reports_table(db)
    row = db.execute("SELECT * FROM impact_reports WHERE id = ?", (report_id,)).fetchone()
    if row is None or (row["owner"] != user["username"] and user["role"] not in {"reviewer", "admin"}):
        raise HTTPException(status_code=404, detail="Impact report not found.")
    return row


def read_document(document: dict) -> dict:
    try:
        with Path(document["extracted_text_path"]).open("rb") as source:
            data = source.read(MAX_BYTES + 1)
    except (KeyError, TypeError, OSError) as error:
        raise HTTPException(status_code=422, detail="A selected document has no readable extracted text.") from error
    if len(data) > MAX_BYTES:
        raise ImpactLimit("A document exceeds the 120,000-byte analysis limit.")
    return {"id": document["id"], "name": document["original_filename"], "text": data.decode("utf-8")}


@router.post("", status_code=201, dependencies=[Depends(limit_workflow("change_impact", 30))])
def create_report(request: AnalysisRequest, user: CurrentUser):
    ids = [request.before_id, request.after_id, *request.policy_ids]
    if len(set(ids)) != len(ids):
        raise HTTPException(status_code=422, detail="Choose distinct versions and policy documents.")
    records = {document["id"]: document for document in list_documents()}
    if any(document_id not in records for document_id in ids):
        raise HTTPException(status_code=404, detail="A selected document was not found.")
    try:
        before, after, *policies = [read_document(records[document_id]) for document_id in ids]
        report = analyze(before, after, policies)
    except (ImpactLimit, UnicodeError) as error:
        raise HTTPException(status_code=422, detail=str(error)) from error
    return impact_report_store().create_report(user["username"], report, ids)


@router.get("")
def list_reports(user: CurrentUser):
    return {"reports": impact_report_store().list_reports(user)}


@router.get("/{report_id}")
def get_report(report_id: str, user: CurrentUser):
    try:
        return impact_report_store().get_report(report_id, user)
    except ReviewNotFoundError as error:
        raise HTTPException(status_code=404, detail="Impact report not found.") from error


@router.post("/{report_id}/review")
def review_report(request: ReviewRequest, report_id: str, user: Annotated[dict, Depends(require_reviewer)]):
    note = request.note.strip()
    if not note:
        raise HTTPException(status_code=422, detail="Enter a reviewer note.")
    try:
        return impact_report_store().review_report(
            report_id, request.decision, user["username"], note,
        )
    except ReviewNotFoundError as error:
        raise HTTPException(status_code=404, detail="Impact report not found.") from error
    except ReviewConflictError as error:
        raise HTTPException(status_code=409, detail="This report already has a review decision.") from error
