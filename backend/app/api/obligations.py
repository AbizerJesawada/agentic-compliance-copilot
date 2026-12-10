"""Obligation graph API with human review and audit export."""

from __future__ import annotations

import csv
import io
import json
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import Response
from pydantic import BaseModel, Field

from app.api.access import CurrentUser, limit_workflow, require_reviewer
from app.api.change_impact import read_document
from app.obligations.service import build_obligation_graph
from app.services.core_review_store import ReviewConflictError, ReviewNotFoundError
from app.services.document_registry import list_documents
from app.services.storage import obligation_report_store

router = APIRouter(prefix="/obligations", tags=["Obligations"])
DocumentId = Annotated[str, Field(min_length=1, max_length=100)]


class AnalysisRequest(BaseModel):
    document_ids: list[DocumentId] = Field(min_length=1, max_length=12)
    use_nli: bool = False


class ReviewRequest(BaseModel):
    decision: Literal["accepted", "changes_requested"]
    note: str = Field(min_length=1, max_length=2000)


@router.post("/analyze", status_code=201, dependencies=[Depends(limit_workflow("obligations", 20))])
def analyze_obligations(request: AnalysisRequest, user: CurrentUser):
    ids = request.document_ids
    if len(set(ids)) != len(ids):
        raise HTTPException(422, "Choose distinct documents.")
    registry = {document["id"]: document for document in list_documents()}
    if any(document_id not in registry for document_id in ids):
        raise HTTPException(404, "A selected document was not found.")
    try:
        documents = [read_document(registry[document_id]) for document_id in ids]
    except Exception as error:
        raise HTTPException(422, str(error)) from error
    if any(not document["text"].strip() for document in documents):
        raise HTTPException(422, "Each selected document must contain extracted text.")

    analysis = build_obligation_graph(documents, use_nli=request.use_nli)
    return obligation_report_store().create_report(user["username"], analysis, ids)


@router.get("")
def list_obligation_reports(user: CurrentUser):
    return {"reports": obligation_report_store().list_reports(user)}


@router.get("/{report_id}")
def get_obligation_report(report_id: str, user: CurrentUser):
    try:
        return obligation_report_store().get_report(report_id, user)
    except ReviewNotFoundError as error:
        raise HTTPException(404, "Obligation report not found.") from error


@router.post("/{report_id}/review")
def review_obligation_report(
    report_id: str,
    request: ReviewRequest,
    user: Annotated[dict, Depends(require_reviewer)],
):
    try:
        return obligation_report_store().review_report(
            report_id, request.decision, user["username"], request.note,
        )
    except ReviewNotFoundError as error:
        raise HTTPException(404, "Obligation report not found.") from error
    except ReviewConflictError as error:
        raise HTTPException(409, "This obligation report already has a reviewer decision.") from error


@router.get("/{report_id}/export")
def export_obligation_report(report_id: str, user: CurrentUser, format: str = "json"):
    try:
        payload = obligation_report_store().get_report(report_id, user)
    except ReviewNotFoundError as error:
        raise HTTPException(404, "Obligation report not found.") from error
    if format == "json":
        return Response(
            content=json.dumps(payload, indent=2, ensure_ascii=False),
            media_type="application/json",
            headers={"Content-Disposition": f'attachment; filename="obligations-{report_id}.json"'},
        )
    if format != "csv":
        raise HTTPException(422, "Choose json or csv.")
    output = io.StringIO()
    writer = csv.writer(output)
    writer.writerow([
        "obligation_id", "document", "modality", "actor", "action", "object",
        "deadline", "condition", "exception", "scope", "confidence", "needs_review",
        "test_type", "priority", "procedure", "evidence_request", "acceptance_criteria", "quote",
    ])
    tests = {test["obligation_id"]: test for test in payload["analysis"]["evidence_tests"]}
    for obligation in payload["analysis"]["obligations"]:
        test = tests.get(obligation["id"], {})
        writer.writerow([
            obligation["id"], obligation["document_name"], obligation["modality"],
            obligation.get("actor"), obligation["action"], obligation.get("object"),
            obligation.get("deadline"), obligation.get("condition"), obligation.get("exception"),
            obligation.get("scope"), obligation["confidence"], obligation["needs_review"],
            test.get("test_type"), test.get("priority"), test.get("procedure"),
            test.get("evidence_request"), test.get("acceptance_criteria"), obligation["quote"],
        ])
    return Response(
        content=output.getvalue(),
        media_type="text/csv",
        headers={"Content-Disposition": f'attachment; filename="obligations-{report_id}.csv"'},
    )
