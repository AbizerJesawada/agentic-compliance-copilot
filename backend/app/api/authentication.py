from fastapi import APIRouter, HTTPException, Request, Response
from app.api.access import CurrentUser, check_origin
from app.core.config import settings
from pydantic import BaseModel, Field

from app.core.workflow_limits import workflow_limiter
from app.services.audit_trail import log_action
from app.services.auth import SESSION_COOKIE, authenticate_user, create_token, revoke_token

router = APIRouter(prefix="/documents/auth", tags=["Authentication"])

LOGIN_ATTEMPT_LIMIT = 10


class LoginRequest(BaseModel):
    username: str = Field(min_length=1, max_length=100)
    password: str = Field(min_length=1, max_length=512)


@router.post("/login")
def login(request: LoginRequest, http_request: Request, response: Response):
    check_origin(http_request)
    client = http_request.client.host if http_request.client else "unknown"
    # Separate buckets stop username spraying from one IP and distributed
    # guessing of one account. Never trust spoofable forwarded headers here.
    retry, reservations = workflow_limiter.reserve([
        (client, "login_ip", LOGIN_ATTEMPT_LIMIT),
        (request.username.casefold(), "login_account", LOGIN_ATTEMPT_LIMIT),
    ])
    if retry:
        raise HTTPException(
            429,
            "Too many failed sign-in attempts. Try again shortly.",
            headers={"Retry-After": str(retry)},
        )

    user = authenticate_user(username=request.username, password=request.password)
    if not user:
        log_action(
            action="auth.login_failed",
            username=request.username,
            details={"client": client},
        )
        raise HTTPException(status_code=401, detail="Invalid username or password.")

    workflow_limiter.release(reservations)
    token = create_token(username=user["username"], role=user["role"])
    response.set_cookie(
        SESSION_COOKIE, token, max_age=settings.token_ttl_hours * 3600,
        httponly=True, secure=settings.secure_cookies, samesite="lax", path="/",
    )
    response.headers["Cache-Control"] = "no-store"
    log_action(action="auth.login", username=user["username"], details={"client": client})
    return {
        "token": token,
        "user": {"username": user["username"], "role": user["role"]},
    }


@router.get("/me")
def me(user: CurrentUser, response: Response):
    response.headers["Cache-Control"] = "no-store"
    return {"user": user}


@router.post("/logout")
def logout(http_request: Request, response: Response):
    # Idempotent even for an expired session, but cookie logout still needs CSRF protection.
    authorization = http_request.headers.get("authorization", "")
    bearer_token = authorization[7:] if authorization.lower().startswith("bearer ") else None
    cookie_token = http_request.cookies.get(SESSION_COOKIE)
    if cookie_token:
        check_origin(http_request, require=True)
    else:
        check_origin(http_request)
    for token in {cookie_token, bearer_token} - {None}:
        revoke_token(token)
    response.delete_cookie(SESSION_COOKIE, path="/", httponly=True,
                           secure=settings.secure_cookies, samesite="lax")
    response.headers["Cache-Control"] = "no-store"
    return {"ok": True}
