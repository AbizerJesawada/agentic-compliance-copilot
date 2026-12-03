import os
import sqlite3

from fastapi import FastAPI, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse

from app.api.authentication import router as auth_router
from app.api.agent import router as agent_router
from app.api.assistant import router as assistant_router
from app.api.documents import router as documents_router
from app.api.change_impact import router as change_impact_router
from app.api.control_monitoring import router as control_monitoring_router
from app.api.evaluation import router as evaluation_router
from app.api.evidence_investigations import router as evidence_investigations_router
from app.api.obligations import router as obligations_router
from app.core.config import settings
from app.core.logging import RequestContextMiddleware, configure_logging
from app.core.workspace_store import initialize_database, transaction

configure_logging()
initialize_database()

app = FastAPI(
    title="Agentic Compliance Copilot API",
    version="2.0.0",
    description="Evidence-grounded compliance intelligence: retrieval, NLI verification, obligation graphs, and human review.",
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=list(settings.cors_origins),
    allow_credentials=False,
    allow_methods=["*"],
    allow_headers=["*"],
)
app.add_middleware(RequestContextMiddleware)

app.include_router(auth_router)
app.include_router(assistant_router)
app.include_router(documents_router)
app.include_router(evaluation_router)
app.include_router(change_impact_router)
app.include_router(control_monitoring_router)
app.include_router(evidence_investigations_router)
app.include_router(obligations_router)
app.include_router(agent_router)


@app.exception_handler(Exception)
async def unhandled_exception_handler(request: Request, error: Exception):
    import logging
    logging.getLogger("compliance.error").exception("unhandled request error")
    return JSONResponse(
        status_code=500,
        content={"detail": "The request could not be completed.", "request_id": request.headers.get("x-request-id")},
    )


@app.get("/health")
def health_check():
    return {
        "status": "ok",
        "service": "agentic-compliance-copilot-backend",
        "version": app.version,
    }


@app.get("/ready")
def readiness_check():
    checks = {"workspace_storage": False}
    try:
        with transaction() as db:
            db.execute("SELECT 1").fetchone()
        checks["workspace_storage"] = True
    except (OSError, sqlite3.Error) as error:
        raise HTTPException(status_code=503, detail="Workspace storage is unavailable.") from error
    return {"status": "ready", "checked": checks, "environment": settings.environment}
