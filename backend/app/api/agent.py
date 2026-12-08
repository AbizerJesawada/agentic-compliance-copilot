"""Evidence investigation agent API."""

from __future__ import annotations

import json
from datetime import datetime, timezone
from sqlite3 import Row
from typing import Annotated, Literal
from uuid import uuid4

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import Response
from pydantic import BaseModel, Field

from app.agent.runtime import EvidenceAgent, single_shot
from app.api.access import CurrentUser, limit_workflow, require_reviewer
from app.core.migrations import ensure_schema_objects
from app.core.workspace_store import transaction
from app.services.audit_trail import append_audit

router = APIRouter(prefix="/agent", tags=["Agent"])

SUMMARY_COLUMNS = (
    "id, owner, created_at, goal, verdict, sufficiency, requires_review, "
    "steps, termination, elapsed_ms, status, reviewer, reviewed_at, note"
)


class InvestigateRequest(BaseModel):
    goal: str = Field(min_length=3, max_length=2000)
    top_k: int = Field(default=6, ge=1, le=20)
    max_steps: int = Field(default=8, ge=1, le=20)
    compare: bool = False


class ReviewRequest(BaseModel):
    decision: Literal["accepted", "changes_requested"]
    note: str = Field(min_length=1, max_length=2000)


def ensure_table(db) -> None:
    db.row_factory = Row
    ensure_schema_objects(db, 8)


def visible_row(db, run_id: str, user: dict) -> Row:
    ensure_table(db)
    db.row_factory = Row
    row = db.execute("SELECT * FROM agent_runs WHERE id = ?", (run_id,)).fetchone()
    if row is None or (
        row["owner"] != user["username"] and user["role"] not in {"reviewer", "admin"}
    ):
        raise HTTPException(404, "Agent run not found.")
    return row


def serialise(row: Row) -> dict:
    payload = {key: row[key] for key in row.keys() if key != "data"}
    payload["requires_review"] = bool(payload["requires_review"])
    payload["result"] = json.loads(row["data"])
    return payload


@router.post("/investigate", status_code=201, dependencies=[Depends(limit_workflow("agent", 30))])
def investigate(request: InvestigateRequest, user: CurrentUser):
    agent = EvidenceAgent()
    result = agent.run(request.goal, top_k=request.top_k, max_steps=request.max_steps)
    if request.compare:
        result["comparison"] = {
            "agent": {
                "verdict": result["verdict"],
                "sufficiency": result["sufficiency"],
                "tool_calls": result["steps"],
                "elapsed_ms": result["elapsed_ms"],
            },
            "single_shot": single_shot(request.goal, top_k=request.top_k),
        }
    run_id = str(uuid4())
    metrics = result["sufficiency"]
    with transaction() as db:
        ensure_table(db)
        db.execute(
            "INSERT INTO agent_runs (id, owner, created_at, goal, verdict, sufficiency, "
            "requires_review, steps, termination, elapsed_ms, data) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                run_id, user["username"], datetime.now(timezone.utc).isoformat(),
                request.goal, result["verdict"], metrics["score"],
                1 if result["requires_review"] else 0, result["steps"],
                result["termination"], result["elapsed_ms"],
                json.dumps(result, ensure_ascii=False),
            ),
        )
        append_audit(db, "agent.investigated", user["username"], {
            "run_id": run_id, "verdict": result["verdict"], "steps": result["steps"],
        })
        return serialise(visible_row(db, run_id, user))


@router.get("/runs")
def list_runs(user: CurrentUser):
    with transaction() as db:
        ensure_table(db)
        if user["role"] in {"reviewer", "admin"}:
            rows = db.execute(
                f"SELECT {SUMMARY_COLUMNS} FROM agent_runs ORDER BY created_at DESC, id LIMIT 50"
            ).fetchall()
        else:
            rows = db.execute(
                f"SELECT {SUMMARY_COLUMNS} FROM agent_runs WHERE owner = ? "
                "ORDER BY created_at DESC, id LIMIT 50",
                (user["username"],),
            ).fetchall()
        return {"runs": [dict(row) for row in rows]}


@router.get("/runs/{run_id}")
def get_run(run_id: str, user: CurrentUser):
    with transaction() as db:
        return serialise(visible_row(db, run_id, user))


@router.post("/runs/{run_id}/review")
def review_run(
    run_id: str,
    request: ReviewRequest,
    user: Annotated[dict, Depends(require_reviewer)],
):
    with transaction() as db:
        visible_row(db, run_id, user)
        result = db.execute(
            "UPDATE agent_runs SET status = ?, reviewer = ?, reviewed_at = ?, note = ? "
            "WHERE id = ? AND status = 'pending_review'",
            (
                request.decision, user["username"],
                datetime.now(timezone.utc).isoformat(), request.note, run_id,
            ),
        )
        if result.rowcount != 1:
            raise HTTPException(409, "This agent run already has a reviewer decision.")
        append_audit(db, "agent.reviewed", user["username"], {
            "run_id": run_id, "decision": request.decision,
        })
        return serialise(visible_row(db, run_id, user))


@router.get("/runs/{run_id}/export")
def export_run(run_id: str, user: CurrentUser):
    with transaction() as db:
        payload = serialise(visible_row(db, run_id, user))
    return Response(
        content=json.dumps(payload, indent=2, ensure_ascii=False),
        media_type="application/json",
        headers={"Content-Disposition": f'attachment; filename="agent-run-{run_id}.json"'},
    )
