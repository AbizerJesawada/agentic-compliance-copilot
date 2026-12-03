"""Document reporting, export, and audit endpoints.

Split from the main documents router so the upload/search/analysis surface and
the reporting surface can evolve independently. Route paths are unchanged.
"""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import Response

from app.api.access import CurrentUser, current_user, require_reviewer
from app.services.audit_trail import count_audit_entries, list_audit_entries
from app.services.control_review import list_controls
from app.services.document_registry import list_documents
from app.services.rag_evaluator import list_evaluation_reports
from app.services.report_export import (
    controls_to_csv,
    risk_report_to_csv,
    risk_report_to_pdf,
)
from app.services.risk_reports import load_analyzed_risks

router = APIRouter(dependencies=[Depends(current_user)])


@router.get("/export/risk-report")
def export_risk_report(user: CurrentUser, format: str = "csv"):
    if format not in {"csv", "pdf"}:
        raise HTTPException(status_code=422, detail="Choose csv or pdf.")
    try:
        analyzed_risks = load_analyzed_risks(
            user["username"], include_legacy=user["role"] == "admin",
        )
        if format == "pdf":
            content, media_type = risk_report_to_pdf(analyzed_risks)
        else:
            content, media_type = risk_report_to_csv(analyzed_risks)
    except Exception as error:
        raise HTTPException(
            status_code=400,
            detail=f"Export failed: {str(error)}",
        )

    return Response(
        content=content,
        media_type=media_type,
        headers={"Content-Disposition": f"attachment; filename=risk-report.{format}"},
    )


@router.get("/export/controls")
def export_controls(format: str = "csv", status: str | None = None):
    controls = list_controls(status=status)
    try:
        content, media_type = controls_to_csv(controls)
    except Exception as error:
        raise HTTPException(
            status_code=400,
            detail=f"Export failed: {str(error)}",
        )

    return Response(
        content=content,
        media_type=media_type,
        headers={"Content-Disposition": "attachment; filename=controls.csv"},
    )


@router.get("/audit-log")
def get_audit_log(
    user: Annotated[dict, Depends(require_reviewer)], limit: int = 100,
):
    if limit < 1:
        raise HTTPException(
            status_code=400,
            detail="Limit must be at least 1.",
        )
    return {"entries": list_audit_entries(limit=min(limit, 1000))}


@router.get("/stats/dashboard")
def get_dashboard_stats():
    documents = list_documents()
    controls = list_controls()
    indexed_documents = [
        document for document in documents if document.get("status") == "indexed"
    ]
    pending_controls = [
        control for control in controls if control.get("status") == "pending_review"
    ]
    approved_controls = [
        control for control in controls if control.get("status") == "approved"
    ]
    rejected_controls = [
        control for control in controls if control.get("status") == "rejected"
    ]
    return {
        "document_count": len(documents),
        "indexed_document_count": len(indexed_documents),
        "total_character_count": sum(
            document.get("character_count", 0) for document in documents
        ),
        "control_count": len(controls),
        "pending_control_count": len(pending_controls),
        "approved_control_count": len(approved_controls),
        "rejected_control_count": len(rejected_controls),
        "audit_entry_count": count_audit_entries(),
        "evaluation_report_count": len(list_evaluation_reports(limit=1000)),
    }
