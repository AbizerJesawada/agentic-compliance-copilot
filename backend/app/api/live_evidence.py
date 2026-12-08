"""Read-only provider collection; writes only local assurance snapshots."""
from typing import Annotated

from fastapi import APIRouter, Depends, Query
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from fastapi.routing import APIRoute

from app.api.access import CurrentUser, limit_workflow, require_reviewer
from app.core.workspace_store import transaction
from app.services.assurance_store import create_record, get_record, list_records
from app.services.live_evidence import ImportRequest, ScopeRequest, collect, evaluate

class SafeValidationRoute(APIRoute):
    def get_route_handler(self):
        handler = super().get_route_handler()

        async def safe_handler(request):
            try:
                return await handler(request)
            except RequestValidationError:
                # Default validation errors echo arbitrary input (including a
                # mistakenly submitted token). Never reflect request values.
                return JSONResponse(status_code=422, content={"detail": "Invalid live evidence payload; see the documented schema and limits."})
        return safe_handler


router = APIRouter(prefix="/live-evidence", tags=["Live evidence"], route_class=SafeValidationRoute)
Reviewer = Annotated[dict, Depends(require_reviewer)]


@router.get("/runs")
def runs(user: CurrentUser, limit: Annotated[int, Query(ge=1, le=100)] = 50,
         offset: Annotated[int, Query(ge=0)] = 0):
    with transaction() as db:
        return {"records": list_records(db, "live_run", user, limit=limit, offset=offset)}


@router.get("/runs/{record_id}")
def run(record_id: str, user: CurrentUser):
    with transaction() as db:
        return get_record(db, record_id, "live_run", user)


@router.post("/collect", status_code=201, dependencies=[Depends(limit_workflow("live_collect", 6))])
def create(request: ScopeRequest, user: Reviewer):
    result = collect(request)
    with transaction() as db:
        return create_record(db, "live_run", user["username"], result, "live_evidence.collected")


@router.post("/import", status_code=201, dependencies=[Depends(limit_workflow("live_import", 30))])
def import_run(request: ImportRequest, user: Reviewer):
    result = evaluate(request, request.fixture, "imported_unverified")
    with transaction() as db:
        return create_record(db, "live_run", user["username"], result, "live_evidence.imported")
