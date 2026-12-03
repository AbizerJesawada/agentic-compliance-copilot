from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, Field

from app.core.workflow_limits import workflow_limiter
from app.services.audit_trail import log_action
from app.services.auth import authenticate_user, create_token

router = APIRouter(prefix="/documents/auth", tags=["Authentication"])

LOGIN_ATTEMPT_LIMIT = 10


class LoginRequest(BaseModel):
    username: str = Field(min_length=1, max_length=100)
    password: str = Field(min_length=1, max_length=512)


@router.post("/login")
def login(request: LoginRequest, http_request: Request):
    client = http_request.client.host if http_request.client else "unknown"
    bucket = f"{client}:{request.username}"

    retry = workflow_limiter.blocked_for(bucket, "login", LOGIN_ATTEMPT_LIMIT)
    if retry:
        raise HTTPException(
            429,
            "Too many failed sign-in attempts. Try again shortly.",
            headers={"Retry-After": str(retry)},
        )

    user = authenticate_user(username=request.username, password=request.password)
    if not user:
        workflow_limiter.record(bucket, "login", LOGIN_ATTEMPT_LIMIT)
        log_action(
            action="auth.login_failed",
            username=request.username,
            details={"client": client},
        )
        raise HTTPException(status_code=401, detail="Invalid username or password.")

    workflow_limiter.clear(bucket, "login")
    token = create_token(username=user["username"], role=user["role"])
    log_action(action="auth.login", username=user["username"], details={"client": client})
    return {
        "token": token,
        "user": {"username": user["username"], "role": user["role"]},
    }
