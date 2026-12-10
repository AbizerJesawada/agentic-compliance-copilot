import sqlite3

from fastapi import FastAPI, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse

from app.services.cutover_readiness import assert_ready

from app.api.authentication import router as auth_router
from app.api.agent import router as agent_router
from app.api.assistant import router as assistant_router
from app.api.documents import router as documents_router
from app.api.change_impact import router as change_impact_router
from app.api.control_monitoring import router as control_monitoring_router
from app.api.evaluation import router as evaluation_router
from app.api.evidence_investigations import router as evidence_investigations_router
from app.api.obligations import router as obligations_router
from app.api.live_evidence import router as live_evidence_router
from app.api.exceptions import router as exceptions_router
from app.api.compliance_replay import router as compliance_replay_router
from app.api.auditor_room import router as auditor_room_router
from app.api.vendor_promises import router as vendor_promises_router
from app.core.config import settings
from app.core.logging import RequestContextMiddleware, configure_logging
from app.core.workspace_store import initialize_database, transaction

configure_logging()
initialize_database()

assert_ready()

app = FastAPI(
    title="Agentic Compliance Copilot API",
    version="2.1.0",
    description="Evidence-grounded compliance intelligence: retrieval, NLI verification, obligation graphs, and human review.",
    docs_url=None if settings.secure_cookies else "/docs",
    redoc_url=None if settings.secure_cookies else "/redoc",
    openapi_url=None if settings.secure_cookies else "/openapi.json",
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=list(settings.cors_origins),
    allow_credentials=True,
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
app.include_router(live_evidence_router)
app.include_router(exceptions_router)
app.include_router(compliance_replay_router)
app.include_router(auditor_room_router)
app.include_router(vendor_promises_router)


@app.exception_handler(Exception)
async def unhandled_exception_handler(request: Request, error: Exception):
    import logging
    logging.getLogger("compliance.error").exception("unhandled request error")
    return JSONResponse(
        status_code=500,
        content={"detail": "The request could not be completed.", "request_id": getattr(request.state, "request_id", None)},
        headers={"Cache-Control": "no-store", "X-Content-Type-Options": "nosniff"},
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
    if settings.storage_backend == "postgres":
        checks = {"postgres": False, "redis": False, "object_storage": False}
        try:
            import psycopg

            with psycopg.connect(settings.postgres_url, connect_timeout=3) as connection:
                connection.execute("SELECT 1")
            checks["postgres"] = True
        except Exception as error:
            raise HTTPException(status_code=503, detail="Postgres is unavailable.") from error
        try:
            import redis

            redis.Redis.from_url(settings.redis_url, socket_timeout=3).ping()
            checks["redis"] = True
        except Exception as error:
            raise HTTPException(status_code=503, detail="Redis is unavailable.") from error
        try:
            import boto3
            from botocore.config import Config

            boto3.client(
                "s3", endpoint_url=settings.s3_endpoint,
                aws_access_key_id=settings.s3_access_key,
                aws_secret_access_key=settings.s3_secret_key,
                region_name="us-east-1",
                config=Config(signature_version="s3v4", s3={"addressing_style": "path"}),
            ).head_bucket(Bucket=settings.s3_bucket)
            checks["object_storage"] = True
        except Exception as error:
            raise HTTPException(status_code=503, detail="Object storage is unavailable.") from error
        return {"status": "ready", "checked": checks, "environment": settings.environment}

    checks = {"workspace_storage": False}
    try:
        with transaction() as db:
            db.execute("SELECT 1").fetchone()
        checks["workspace_storage"] = True
    except (OSError, sqlite3.Error) as error:
        raise HTTPException(status_code=503, detail="Workspace storage is unavailable.") from error
    return {"status": "ready", "checked": checks, "environment": settings.environment}
