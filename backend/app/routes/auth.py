from app.core import validation as v
from app.routes.router import SESSION_COOKIE, Response, Request, route
from app.services import account_service as accounts


def _cookie(req: Request, value: str, max_age: int) -> tuple:
    parts = [f"{SESSION_COOKIE}={value}", "Path=/", "HttpOnly", "SameSite=Strict", f"Max-Age={max_age}"]
    if req.ctx.settings.cookie_secure:
        parts.append("Secure")
    return ("Set-Cookie", "; ".join(parts))


@route("GET", "/api/health", auth=False, tag="System", summary="Liveness probe")
def health(req: Request):
    return {"status": "healthy", "service": "scopeledger-api", "demo_accounts": req.ctx.settings.seed_demo}


@route("POST", "/api/auth/login", auth=False, tag="Auth", summary="Sign in (sets an HttpOnly session cookie)")
def login(req: Request):
    body = req.json()
    email = v.email(body)
    password = v.text(body, "password", max_len=256)
    token, user = accounts.login(req.ctx, email, password, req.ip)
    return Response(200, {"access_token": token, "token_type": "bearer", "user": user},
                    headers=[_cookie(req, token, req.ctx.settings.token_ttl_seconds)])


@route("POST", "/api/auth/logout", auth=False, tag="Auth", summary="Clear the session cookie")
def logout(req: Request):
    return Response(200, {"message": "Signed out."}, headers=[_cookie(req, "", 0)])


@route("POST", "/api/auth/logout-all", tag="Auth", summary="Revoke every session for the current user")
def logout_all(req: Request):
    accounts.logout_everywhere(req.ctx, req.user, req.ip)
    return Response(200, {"message": "All sessions revoked."}, headers=[_cookie(req, "", 0)])


@route("GET", "/api/auth/session", auth=False, tag="Auth", summary="Current user or null (never 401; used on page load)")
def session(req: Request):
    from app.core.errors import AppError
    from app.routes.router import authenticate
    try:
        authenticate(req)
    except AppError:
        return {"user": None}
    return {"user": req.user}


@route("GET", "/api/auth/me", tag="Auth", summary="Current user")
def me(req: Request):
    return {"user": req.user}


@route("POST", "/api/auth/change-password", tag="Auth", summary="Change password (revokes other sessions)")
def change_password(req: Request):
    body = req.json()
    accounts.change_password(req.ctx, req.user, v.text(body, "current_password", max_len=256),
                             v.text(body, "new_password", max_len=256), req.ip)
    return Response(200, {"message": "Password changed. Please sign in again."}, headers=[_cookie(req, "", 0)])


@route("POST", "/api/auth/forgot-password", auth=False, tag="Auth", summary="Request a password-reset e-mail")
def forgot_password(req: Request):
    accounts.request_password_reset(req.ctx, v.email(req.json()), req.ip)
    return {"message": "If that account exists, a reset link has been sent."}


@route("POST", "/api/auth/reset-password", auth=False, tag="Auth", summary="Complete a password reset with a one-time token")
def reset_password(req: Request):
    body = req.json()
    accounts.complete_password_reset(req.ctx, v.text(body, "token", max_len=200), v.text(body, "new_password", max_len=256), req.ip)
    return {"message": "Password updated. You can now sign in."}


@route("POST", "/api/invites/inspect", auth=False, tag="Auth", summary="Look up an invitation token")
def invite_inspect(req: Request):
    return accounts.inspect_invite(req.ctx, v.text(req.json(), "token", max_len=200))


@route("POST", "/api/invites/accept", auth=False, tag="Auth", summary="Accept an invitation and set a password")
def invite_accept(req: Request):
    body = req.json()
    user = accounts.accept_invite(req.ctx, v.text(body, "token", max_len=200), v.text(body, "password", max_len=256), req.ip)
    return Response(201, {"user": user})
