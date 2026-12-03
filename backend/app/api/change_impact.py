import json
from sqlite3 import Row
from datetime import datetime, timezone
from pathlib import Path
from typing import Annotated, Literal
from uuid import uuid4

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field

from app.api.access import CurrentUser, limit_workflow, require_reviewer
from app.core.workspace_store import transaction
from app.services.audit_trail import append_audit
from app.services.change_impact import MAX_BYTES, ImpactLimit, analyze
from app.services.document_registry import list_documents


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
    db.execute(
        "CREATE TABLE IF NOT EXISTS impact_reports ("
        "id TEXT PRIMARY KEY, owner TEXT NOT NULL, created_at TEXT NOT NULL, "
        "status TEXT NOT NULL CHECK (status IN ('pending_review','reviewed','changes_requested')), "
        "data TEXT NOT NULL, reviewer TEXT, reviewed_at TEXT, note TEXT)"
    )
    db.execute(
        "CREATE INDEX IF NOT EXISTS impact_reports_by_owner "
        "ON impact_reports (owner, created_at DESC)"
    )


def report_summary(row) -> dict:
    return {key: row[key] for key in ("id", "owner", "created_at", "status", "reviewer", "reviewed_at", "note")}


def load_row(db, report_id: str, user: dict):
    ensure_reports_table(db)
    db.row_factory = Row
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

    report_id = str(uuid4())
    timestamp = datetime.now(timezone.utc).isoformat()
    with transaction() as db:
        ensure_reports_table(db)
        db.execute(
            "INSERT INTO impact_reports (id, owner, created_at, status, data) VALUES (?,?,?,?,?)",
            (report_id, user["username"], timestamp, "pending_review", json.dumps(report)),
        )
        append_audit(db, "impact.created", user["username"], {
            "report_id": report_id, "document_ids": ids, "change_count": len(report["changes"]),
        })
        summary = report_summary(load_row(db, report_id, user))
    return {**summary, "analysis": report}


@router.get("")
def list_reports(user: CurrentUser):
    with transaction() as db:
        ensure_reports_table(db)
        db.row_factory = Row
        if user["role"] in {"reviewer", "admin"}:
            rows = db.execute("SELECT * FROM impact_reports ORDER BY created_at DESC LIMIT 30")
        else:
            rows = db.execute(
                "SELECT * FROM impact_reports WHERE owner = ? ORDER BY created_at DESC LIMIT 30",
                (user["username"],),
            )
        return {"reports": [
            {
                **report_summary(row),
                "before_name": analysis["before"]["name"],
                "after_name": analysis["after"]["name"],
                "change_count": len(analysis["changes"]),
            }
            for row in rows for analysis in [json.loads(row["data"])]
        ]}


@router.get("/{report_id}")
def get_report(report_id: str, user: CurrentUser):
    with transaction() as db:
        row = load_row(db, report_id, user)
        return {**report_summary(row), "analysis": json.loads(row["data"])}


@router.post("/{report_id}/review")
def review_report(request: ReviewRequest, report_id: str, user: Annotated[dict, Depends(require_reviewer)]):
    note = request.note.strip()
    if not note:
        raise HTTPException(status_code=422, detail="Enter a reviewer note.")
    with transaction() as db:
        load_row(db, report_id, user)
        result = db.execute(
            "UPDATE impact_reports SET status = ?, reviewer = ?, reviewed_at = ?, note = ? "
            "WHERE id = ? AND status = 'pending_review'",
            (request.decision, user["username"], datetime.now(timezone.utc).isoformat(), note, report_id),
        )
        if result.rowcount != 1:
            raise HTTPException(status_code=409, detail="This report already has a review decision.")
        append_audit(db, "impact." + request.decision, user["username"], {"report_id": report_id})
        row = load_row(db, report_id, user)
        return {**report_summary(row), "analysis": json.loads(row["data"])}
