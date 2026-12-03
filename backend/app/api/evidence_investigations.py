import json
from datetime import date, datetime, timezone
from sqlite3 import Row
from typing import Annotated, Literal
from uuid import uuid4

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field

from app.api.access import CurrentUser, limit_workflow, require_reviewer
from app.api.change_impact import DocumentId, read_document
from app.core.workspace_store import transaction
from app.services.audit_trail import append_audit
from app.services.change_impact import ImpactLimit
from app.services.document_registry import list_documents
from app.services.evidence_investigation import investigate
from app.services.investigation_models import LocalModel, Provider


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
    db.row_factory = Row
    db.execute(
        "CREATE TABLE IF NOT EXISTS evidence_investigations ("
        "id TEXT PRIMARY KEY, owner TEXT NOT NULL, created_at TEXT NOT NULL, "
        "claim TEXT NOT NULL, finding TEXT NOT NULL, data TEXT NOT NULL, "
        "decision TEXT CHECK (decision IN ('supported','contradicted','more_evidence_needed')), "
        "reviewer TEXT, reviewed_at TEXT, note TEXT)"
    )
    db.execute("CREATE INDEX IF NOT EXISTS investigations_by_owner "
               "ON evidence_investigations(owner, created_at DESC, id)")
    db.execute("CREATE INDEX IF NOT EXISTS investigations_recent "
               "ON evidence_investigations(created_at DESC, id)")


SUMMARY = "id, owner, created_at, claim, finding, decision, reviewer, reviewed_at, note"


def visible_report(db, investigation_id, user):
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
    investigation_id = str(uuid4())
    with transaction() as db:
        prepare_store(db)
        db.execute(
            "INSERT INTO evidence_investigations (id, owner, created_at, claim, finding, data) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            (investigation_id, user["username"], datetime.now(timezone.utc).isoformat(),
             request.claim, analysis["finding"], json.dumps(analysis, ensure_ascii=False)),
        )
        append_audit(db, "investigation.created", user["username"], {
            "investigation_id": investigation_id, "document_ids": ids, "finding": analysis["finding"],
        })
        return visible_report(db, investigation_id, user)


@router.get("")
def list_investigations(user: CurrentUser):
    with transaction() as db:
        prepare_store(db)
        if user["role"] in {"reviewer", "admin"}:
            rows = db.execute(f"SELECT {SUMMARY} FROM evidence_investigations ORDER BY created_at DESC, id LIMIT 50")
        else:
            rows = db.execute(
                f"SELECT {SUMMARY} FROM evidence_investigations WHERE owner = ? ORDER BY created_at DESC, id LIMIT 50",
                (user["username"],),
            )
        return {"investigations": [dict(row) for row in rows]}


@router.get("/{investigation_id}")
def get_investigation(investigation_id: str, user: CurrentUser):
    with transaction() as db:
        prepare_store(db)
        return visible_report(db, investigation_id, user)


@router.get("/{investigation_id}/export")
def export_investigation(investigation_id: str, user: CurrentUser):
    report = get_investigation(investigation_id, user)
    return JSONResponse(report, headers={
        "Content-Disposition": f'attachment; filename="investigation-{report["id"]}.json"',
        "Cache-Control": "no-store",
    })


@router.post("/{investigation_id}/review")
def dispose(request: Disposition, investigation_id: str, user: Annotated[dict, Depends(require_reviewer)]):
    with transaction() as db:
        prepare_store(db)
        visible_report(db, investigation_id, user)
        result = db.execute(
            "UPDATE evidence_investigations SET decision = ?, reviewer = ?, reviewed_at = ?, note = ? "
            "WHERE id = ? AND decision IS NULL",
            (request.decision, user["username"], datetime.now(timezone.utc).isoformat(),
             request.note, investigation_id),
        )
        if result.rowcount != 1:
            raise HTTPException(409, "This investigation already has a reviewer decision.")
        append_audit(db, "investigation.reviewed", user["username"], {
            "investigation_id": investigation_id, "decision": request.decision,
        })
        return visible_report(db, investigation_id, user)
