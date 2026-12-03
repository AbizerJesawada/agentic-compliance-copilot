"""Obligation graph API with human review and audit export."""

from __future__ import annotations

import csv
import io
import json
from datetime import datetime, timezone
from sqlite3 import Row
from typing import Annotated, Literal
from uuid import uuid4

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import Response
from pydantic import BaseModel, Field

from app.api.access import CurrentUser, limit_workflow, require_reviewer
from app.api.change_impact import read_document
from app.core.workspace_store import transaction
from app.obligations.service import build_obligation_graph
from app.services.audit_trail import append_audit
from app.services.document_registry import list_documents

router = APIRouter(prefix="/obligations", tags=["Obligations"])
DocumentId = Annotated[str, Field(min_length=1, max_length=100)]


class AnalysisRequest(BaseModel):
    document_ids: list[DocumentId] = Field(min_length=1, max_length=12)
    use_nli: bool = False


class ReviewRequest(BaseModel):
    decision: Literal["accepted", "changes_requested"]
    note: str = Field(min_length=1, max_length=2000)


def ensure_table(db) -> None:
    db.row_factory = Row
    db.execute(
        "CREATE TABLE IF NOT EXISTS obligation_reports ("
        "id TEXT PRIMARY KEY, owner TEXT NOT NULL, created_at TEXT NOT NULL, "
        "status TEXT NOT NULL DEFAULT 'pending_review' "
        "CHECK (status IN ('pending_review','accepted','changes_requested')), "
        "document_count INTEGER NOT NULL, obligation_count INTEGER NOT NULL, "
        "conflict_count INTEGER NOT NULL, high_priority_test_count INTEGER NOT NULL, "
        "data TEXT NOT NULL, reviewer TEXT, reviewed_at TEXT, note TEXT)"
    )
    db.execute(
        "CREATE INDEX IF NOT EXISTS obligation_reports_recent "
        "ON obligation_reports(created_at DESC, id)"
    )
    db.execute(
        "CREATE INDEX IF NOT EXISTS obligation_reports_owner "
        "ON obligation_reports(owner, created_at DESC)"
    )


SUMMARY = (
    "id, owner, created_at, status, document_count, obligation_count, "
    "conflict_count, high_priority_test_count, reviewer, reviewed_at, note"
)


def visible_row(db, report_id: str, user: dict) -> Row:
    ensure_table(db)
    db.row_factory = Row
    row = db.execute("SELECT * FROM obligation_reports WHERE id = ?", (report_id,)).fetchone()
    if row is None or (row["owner"] != user["username"] and user["role"] not in {"reviewer", "admin"}):
        raise HTTPException(404, "Obligation report not found.")
    return row


def serialise(row: Row) -> dict:
    payload = {key: row[key] for key in row.keys() if key != "data"}
    payload["analysis"] = json.loads(row["data"])
    return payload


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
    report_id = str(uuid4())
    summary = analysis["summary"]
    with transaction() as db:
        ensure_table(db)
        db.execute(
            "INSERT INTO obligation_reports (id, owner, created_at, document_count, "
            "obligation_count, conflict_count, high_priority_test_count, data) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (
                report_id, user["username"], datetime.now(timezone.utc).isoformat(),
                summary["document_count"], summary["obligation_count"],
                summary["conflict_count"], summary["high_priority_test_count"],
                json.dumps(analysis, ensure_ascii=False),
            ),
        )
        append_audit(db, "obligations.analyzed", user["username"], {
            "report_id": report_id, "document_ids": ids,
            "obligation_count": summary["obligation_count"],
            "conflict_count": summary["conflict_count"],
        })
        return serialise(visible_row(db, report_id, user))


@router.get("")
def list_obligation_reports(user: CurrentUser):
    with transaction() as db:
        ensure_table(db)
        if user["role"] in {"reviewer", "admin"}:
            rows = db.execute(
                f"SELECT {SUMMARY} FROM obligation_reports ORDER BY created_at DESC, id LIMIT 50"
            ).fetchall()
        else:
            rows = db.execute(
                f"SELECT {SUMMARY} FROM obligation_reports WHERE owner = ? "
                "ORDER BY created_at DESC, id LIMIT 50",
                (user["username"],),
            ).fetchall()
        return {"reports": [dict(row) for row in rows]}


@router.get("/{report_id}")
def get_obligation_report(report_id: str, user: CurrentUser):
    with transaction() as db:
        return serialise(visible_row(db, report_id, user))


@router.post("/{report_id}/review")
def review_obligation_report(
    report_id: str,
    request: ReviewRequest,
    user: Annotated[dict, Depends(require_reviewer)],
):
    with transaction() as db:
        visible_row(db, report_id, user)
        result = db.execute(
            "UPDATE obligation_reports SET status = ?, reviewer = ?, reviewed_at = ?, note = ? "
            "WHERE id = ? AND status = 'pending_review'",
            (
                request.decision, user["username"], datetime.now(timezone.utc).isoformat(),
                request.note, report_id,
            ),
        )
        if result.rowcount != 1:
            raise HTTPException(409, "This obligation report already has a reviewer decision.")
        append_audit(db, "obligations.reviewed", user["username"], {
            "report_id": report_id, "decision": request.decision,
        })
        return serialise(visible_row(db, report_id, user))


@router.get("/{report_id}/export")
def export_obligation_report(report_id: str, user: CurrentUser, format: str = "json"):
    with transaction() as db:
        row = visible_row(db, report_id, user)
        payload = serialise(row)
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
