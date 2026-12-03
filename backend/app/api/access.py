from typing import Annotated

from fastapi import Depends, HTTPException
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from app.core.workflow_limits import workflow_limiter

from app.services.auth import load_users, verify_token


bearer = HTTPBearer(auto_error=False)


def current_user(
    credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(bearer)],
) -> dict:
    claims = verify_token(credentials.credentials) if credentials else None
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
