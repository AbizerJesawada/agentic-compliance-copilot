"""Read-only provider collection; writes only local assurance snapshots."""
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from fastapi.routing import APIRoute

from app.api.access import CurrentUser, limit_workflow, require_reviewer
from app.services.assurance_record_store import AssuranceNotFoundError
from app.services.live_evidence import ImportRequest, ScopeRequest, collect, evaluate
from app.services.storage import assurance_record_store

class SafeValidationRoute(APIRoute):
    def get_route_handler(self):
        handler = super().get_route_handler()

        async def safe_handler(request):
            try:
                return await handler(request)
            except RequestValidationError:
                return JSONResponse(status_code=422, content={"detail": "Invalid live evidence payload; see the documented schema and limits."})
        return safe_handler


router = APIRouter(prefix="/live-evidence", tags=["Live evidence"], route_class=SafeValidationRoute)
Reviewer = Annotated[dict, Depends(require_reviewer)]


@router.get("/runs")
def runs(user: CurrentUser, limit: Annotated[int, Query(ge=1, le=100)] = 50,
         offset: Annotated[int, Query(ge=0)] = 0):
    return {"records": assurance_record_store().list_records(
        "live_run", user, limit=limit, offset=offset,
    )}


@router.get("/runs/{record_id}")
def run(record_id: str, user: CurrentUser):
    try:
        return assurance_record_store().get_record(record_id, "live_run", user)
    except AssuranceNotFoundError as error:
        raise HTTPException(404, "Live evidence run not found.") from error


@router.post("/collect", status_code=201, dependencies=[Depends(limit_workflow("live_collect", 6))])
def create(request: ScopeRequest, user: Reviewer):
    result = collect(request)
    return assurance_record_store().create_record(
        "live_run", user["username"], result, "live_evidence.collected",
    )


@router.post("/import", status_code=201, dependencies=[Depends(limit_workflow("live_import", 30))])
def import_run(request: ImportRequest, user: Reviewer):
    result = evaluate(request, request.fixture, "imported_unverified")
    return assurance_record_store().create_record(
        "live_run", user["username"], result, "live_evidence.imported",
    )
