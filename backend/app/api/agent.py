"""Evidence investigation agent API."""

from __future__ import annotations

import json
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import Response
from pydantic import BaseModel, Field

from app.agent.runtime import EvidenceAgent, single_shot
from app.api.access import CurrentUser, limit_workflow, require_reviewer
from app.services.core_review_store import ReviewConflictError, ReviewNotFoundError
from app.services.storage import agent_run_store

router = APIRouter(prefix="/agent", tags=["Agent"])


class InvestigateRequest(BaseModel):
    goal: str = Field(min_length=3, max_length=2000)
    top_k: int = Field(default=6, ge=1, le=20)
    max_steps: int = Field(default=8, ge=1, le=20)
    compare: bool = False


class ReviewRequest(BaseModel):
    decision: Literal["accepted", "changes_requested"]
    note: str = Field(min_length=1, max_length=2000)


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
    return agent_run_store().create_run(user["username"], request.goal, result)


@router.get("/runs")
def list_runs(user: CurrentUser):
    return {"runs": agent_run_store().list_runs(user)}


@router.get("/runs/{run_id}")
def get_run(run_id: str, user: CurrentUser):
    try:
        return agent_run_store().get_run(run_id, user)
    except ReviewNotFoundError as error:
        raise HTTPException(404, "Agent run not found.") from error


@router.post("/runs/{run_id}/review")
def review_run(
    run_id: str,
    request: ReviewRequest,
    user: Annotated[dict, Depends(require_reviewer)],
):
    try:
        return agent_run_store().review_run(
            run_id, request.decision, user["username"], request.note,
        )
    except ReviewNotFoundError as error:
        raise HTTPException(404, "Agent run not found.") from error
    except ReviewConflictError as error:
        raise HTTPException(409, "This agent run already has a reviewer decision.") from error


@router.get("/runs/{run_id}/export")
def export_run(run_id: str, user: CurrentUser):
    try:
        payload = agent_run_store().get_run(run_id, user)
    except ReviewNotFoundError as error:
        raise HTTPException(404, "Agent run not found.") from error
    return Response(
        content=json.dumps(payload, indent=2, ensure_ascii=False),
        media_type="application/json",
        headers={"Content-Disposition": f'attachment; filename="agent-run-{run_id}.json"'},
    )
