from typing import Annotated

from fastapi import Depends, HTTPException, Request
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from app.core.workflow_limits import workflow_limiter

from app.services.auth import SESSION_COOKIE, load_users, verify_token
from app.core.config import settings


def check_origin(request: Request, *, require=False) -> None:
    origin = request.headers.get("origin")
    if (require and not origin) or (origin is not None and origin not in settings.cors_origins):
        raise HTTPException(403, "Request origin is not allowed.")


bearer = HTTPBearer(auto_error=False)


def current_user(
    request: Request,
    credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(bearer)],
) -> dict:
    # Explicit bearer remains available for API/MCP clients and takes precedence.
    token = credentials.credentials if credentials else request.cookies.get(SESSION_COOKIE)
    if token and not credentials and request.method not in {"GET", "HEAD", "OPTIONS"}:
        check_origin(request, require=True)
    claims = verify_token(token) if token else None
    if claims:
        for user in load_users():
            if user["username"] == claims.get("username") and user["role"] == claims.get("role"):
                return {"username": user["username"], "role": user["role"]}
    raise HTTPException(
        status_code=401,
        detail="Sign in to continue.",
        headers={"WWW-Authenticate": "Bearer"},
    )


CurrentUser = Annotated[dict, Depends(current_user)]


def limit_workflow(operation: str, limit: int):
    def check(user: CurrentUser):
        retry = workflow_limiter.retry_after(user["username"], operation, limit)
        if retry:
            raise HTTPException(429, "Workflow rate limit reached.", headers={"Retry-After": str(retry)})
    return check


def require_reviewer(user: CurrentUser) -> dict:
    if user["role"] not in {"reviewer", "admin"}:
        raise HTTPException(status_code=403, detail="Reviewer access is required.")
    return user
