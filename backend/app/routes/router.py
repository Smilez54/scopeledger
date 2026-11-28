"""Tiny declarative router: routes self-describe, which also feeds the OpenAPI document."""
import json
import re
from dataclasses import dataclass, field
from typing import Any, Callable, Optional
from urllib.parse import parse_qs

from app.core.context import AppContext
from app.core.errors import ForbiddenError, NotFoundError, PayloadTooLargeError, UnauthorizedError, ValidationError
from app.core.security import decode_access_token

SESSION_COOKIE = "sl_session"
CSRF_HEADER_VALUE = "ScopeLedger"
DEFAULT_BODY_LIMIT = 64 * 1024


@dataclass
class Response:
    status: int = 200
    payload: Any = None
    raw: Optional[bytes] = None
    content_type: str = "application/json; charset=utf-8"
    headers: list = field(default_factory=list)


@dataclass
class Route:
    method: str
    template: str
    regex: "re.Pattern"
    handler: Callable
    auth: bool
    roles: Optional[tuple]
    summary: str
    tag: str
    body_limit: int
    status: int


ROUTES: list = []


def route(method: str, template: str, *, auth: bool = True, roles: Optional[tuple] = None, summary: str = "",
          tag: str = "General", body_limit: int = DEFAULT_BODY_LIMIT, status: int = 200):
    regex = re.compile("^" + re.sub(r"\{(\w+)\}", r"(?P<\1>[A-Za-z0-9_\-]+)", template) + "$")

    def deco(fn: Callable) -> Callable:
        ROUTES.append(Route(method, template, regex, fn, auth, roles, summary or fn.__name__.replace("_", " "),
                            tag, body_limit, status))
        return fn

    return deco


class Request:
    def __init__(self, environ: dict, ctx: AppContext, route_: Route, params: dict) -> None:
        self.environ = environ
        self.ctx = ctx
        self.route = route_
        self.params = params
        self.method = environ.get("REQUEST_METHOD", "GET")
        self.query = parse_qs(environ.get("QUERY_STRING", ""))
        self.user: Optional[dict] = None
        self._body: Any = None
        self._cookies: Optional[dict] = None

    @property
    def ip(self) -> str:
        if self.ctx.settings.trust_proxy:
            fwd = self.environ.get("HTTP_X_FORWARDED_FOR", "")
            if fwd:
                return fwd.split(",")[0].strip()
        return self.environ.get("REMOTE_ADDR", "") or "unknown"

    @property
    def user_agent(self) -> str:
        return self.environ.get("HTTP_USER_AGENT", "")

    @property
    def cookies(self) -> dict:
        if self._cookies is None:
            self._cookies = {}
            for part in self.environ.get("HTTP_COOKIE", "").split(";"):
                if "=" in part:
                    k, _, v = part.strip().partition("=")
                    self._cookies[k] = v
        return self._cookies

    def json(self) -> dict:
        if self._body is not None:
            return self._body
        try:
            length = int(self.environ.get("CONTENT_LENGTH") or 0)
        except ValueError:
            length = 0
        if length > self.route.body_limit:
            raise PayloadTooLargeError()
        if length == 0:
            self._body = {}
            return self._body
        raw = self.environ["wsgi.input"].read(length)
        try:
            data = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, ValueError):
            raise ValidationError("Invalid JSON payload.")
        if not isinstance(data, dict):
            raise ValidationError("Request body must be a JSON object.")
        self._body = data
        return data


def match(method: str, path: str):
    path_exists = False
    for r in ROUTES:
        m = r.regex.match(path)
        if m:
            path_exists = True
            if r.method == method:
                return r, m.groupdict(), False
    return None, None, path_exists


def authenticate(req: Request) -> None:
    from app.services.account_service import authenticate_token_claims  # local: avoid import cycle

    header = req.environ.get("HTTP_AUTHORIZATION", "")
    token, via_cookie = None, False
    if header.startswith("Bearer "):
        token = header[7:].strip()
    elif req.cookies.get(SESSION_COOKIE):
        token, via_cookie = req.cookies[SESSION_COOKIE], True
    if not token:
        raise UnauthorizedError()
    if via_cookie and req.method not in ("GET", "HEAD", "OPTIONS"):
        # CSRF defence in depth on top of SameSite=Strict: browsers cannot add this
        # header cross-origin without a CORS preflight, which the allow-list denies.
        if req.environ.get("HTTP_X_REQUESTED_WITH") != CSRF_HEADER_VALUE:
            raise ForbiddenError("Missing CSRF header.")
    claims = decode_access_token(token, req.ctx.settings.secret_key)
    req.user = authenticate_token_claims(req.ctx, claims)


def dispatch(environ: dict, ctx: AppContext) -> Response:
    method = environ.get("REQUEST_METHOD", "GET")
    path = environ.get("PATH_INFO", "/")
    r, params, path_exists = match(method, path)
    if r is None:
        if path_exists:
            return Response(405, {"error": {"code": "METHOD_NOT_ALLOWED", "message": "Method not allowed."}})
        raise NotFoundError("API endpoint not found.")
    req = Request(environ, ctx, r, params)
    if r.auth:
        authenticate(req)
        if r.roles and req.user["role"] not in r.roles:
            raise ForbiddenError()
    result = r.handler(req)
    if isinstance(result, Response):
        return result
    return Response(r.status, result)
