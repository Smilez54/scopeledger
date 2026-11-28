"""WSGI entry point: ``app.main:application`` (or ``create_app`` for custom settings)."""
import json
import logging
import mimetypes
import sys
import threading
import uuid
from http import HTTPStatus
from pathlib import Path
from typing import Optional

BASE_DIR = Path(__file__).resolve().parents[1]
if str(BASE_DIR) not in sys.path:
    sys.path.insert(0, str(BASE_DIR))

from app.core.config import Settings, get_settings
from app.core.context import AppContext
from app.core.errors import AppError, NotFoundError, RateLimitError
from app.core.security import RateLimiter
from app.db.database import Database
from app.db.seed import bootstrap, seed_demo
from app.routes import admin, auth, deliverables, misc, retainers  # noqa: F401  (registers routes)
from app.routes.router import Response, dispatch
from app.services import jobs

log = logging.getLogger("scopeledger")

CSP = (
    "default-src 'self'; script-src 'self'; style-src 'self' https://fonts.googleapis.com; "
    "font-src https://fonts.gstatic.com; img-src 'self' data:; connect-src 'self'; "
    "frame-ancestors 'none'; base-uri 'none'; form-action 'self'; object-src 'none'"
)


def _status_line(code: int) -> str:
    try:
        return f"{code} {HTTPStatus(code).phrase}"
    except ValueError:
        return f"{code} Unknown"


def create_app(settings: Optional[Settings] = None, *, start_background: bool = False):
    settings = settings or get_settings()
    ctx = AppContext(settings=settings, db=Database(settings.db_path), limiter=RateLimiter())
    bootstrap(ctx)
    if settings.seed_demo:
        seed_demo(ctx)
    if start_background and settings.jobs_enabled:
        jobs.start_thread(ctx)

    frontend = settings.frontend_dir.resolve()

    def security_headers(is_api: bool) -> list:
        h = [
            ("Content-Security-Policy", CSP),
            ("X-Content-Type-Options", "nosniff"),
            ("X-Frame-Options", "DENY"),
            ("Referrer-Policy", "no-referrer"),
            ("Permissions-Policy", "camera=(), microphone=(), geolocation=()"),
            ("Cross-Origin-Opener-Policy", "same-origin"),
            ("Cache-Control", "no-store" if is_api else "no-cache"),
        ]
        if settings.cookie_secure:
            h.append(("Strict-Transport-Security", "max-age=31536000; includeSubDomains"))
        return h

    def cors_headers(environ: dict) -> list:
        origin = environ.get("HTTP_ORIGIN", "").rstrip("/")
        if origin and origin in settings.cors_origins:
            return [
                ("Access-Control-Allow-Origin", origin),
                ("Vary", "Origin"),
                ("Access-Control-Allow-Credentials", "true"),
                ("Access-Control-Allow-Methods", "GET, POST, PATCH, DELETE, OPTIONS"),
                ("Access-Control-Allow-Headers", "Authorization, Content-Type, X-Requested-With"),
            ]
        return []

    def json_response(status: int, payload: dict, extra: list) -> tuple:
        body = json.dumps(payload).encode("utf-8")
        return _status_line(status), [("Content-Type", "application/json; charset=utf-8"),
                                       ("Content-Length", str(len(body)))] + extra, body

    def serve_static(path: str) -> tuple:
        rel = path.lstrip("/") or "index.html"
        target = (frontend / rel).resolve()
        if not target.is_file() or not target.is_relative_to(frontend):
            if "." in Path(rel).name:  # a missing asset must 404, not return the SPA shell
                raise NotFoundError("Not found.")
            target = frontend / "index.html"
        body = target.read_bytes()
        ctype = mimetypes.guess_type(target.name)[0] or "application/octet-stream"
        if ctype.startswith("text/") or ctype in ("application/javascript", "application/json"):
            ctype += "; charset=utf-8"
        return "200 OK", [("Content-Type", ctype), ("Content-Length", str(len(body)))], body

    def application(environ: dict, start_response):
        path = environ.get("PATH_INFO", "/")
        method = environ.get("REQUEST_METHOD", "GET")
        is_api = path.startswith("/api/")
        request_id = uuid.uuid4().hex[:12]
        extra = cors_headers(environ) + security_headers(is_api) + [("X-Request-Id", request_id)]
        try:
            jobs.maybe_run(ctx)
            if method == "OPTIONS":
                status, headers, body = ("204 No Content" if cors_headers(environ) else "403 Forbidden",
                                         extra + [("Content-Length", "0")], b"")
            elif is_api:
                res: Response = dispatch(environ, ctx)
                if res.raw is not None:
                    body = res.raw
                else:
                    body = json.dumps(res.payload).encode("utf-8") if res.payload is not None else b""
                status = _status_line(res.status)
                headers = [("Content-Type", res.content_type), ("Content-Length", str(len(body)))] + res.headers + extra
                if method != "GET" and res.status < 400:
                    _deliver(ctx)
            elif method in ("GET", "HEAD"):
                status, headers, body = serve_static(path)
                headers += extra
            else:
                status, headers, body = json_response(405, {"error": {"code": "METHOD_NOT_ALLOWED", "message": "Method not allowed."}}, extra)
        except AppError as err:
            more = [("Retry-After", str(err.retry_after))] if isinstance(err, RateLimitError) else []
            status, headers, body = json_response(
                err.status_code, {"error": {"code": err.code, "message": err.message, "details": err.details}}, extra + more)
        except Exception:  # noqa: BLE001
            log.exception("unhandled error request_id=%s %s %s", request_id, method, path)
            status, headers, body = json_response(
                500, {"error": {"code": "INTERNAL_SERVER_ERROR", "message": f"Unexpected server error (ref {request_id}).",
                                "details": {}}}, extra)
        start_response(status, headers)
        return [b"" if method == "HEAD" else body]

    application.ctx = ctx  # exposed for tests and tooling
    return application


def _deliver(ctx: AppContext) -> None:
    """Send queued e-mail after a committed write. SMTP is slow, so it never blocks the response."""
    from app.services.notification_service import flush_outbox
    if ctx.settings.smtp_host:
        threading.Thread(target=flush_outbox, args=(ctx,), daemon=True).start()
    else:
        flush_outbox(ctx)  # dev mode: just logs, effectively free


_default_app = None


def application(environ, start_response):
    """Lazy module-level WSGI callable for gunicorn/uwsgi: ``app.main:application``."""
    global _default_app
    if _default_app is None:
        _default_app = create_app(start_background=True)
    return _default_app(environ, start_response)


def main() -> None:
    from wsgiref.simple_server import WSGIRequestHandler, WSGIServer, make_server
    from socketserver import ThreadingMixIn

    class ThreadingWSGIServer(ThreadingMixIn, WSGIServer):
        daemon_threads = True

    class QuietHandler(WSGIRequestHandler):
        def log_message(self, fmt, *args):  # noqa: D401
            log.info("%s %s", self.address_string(), fmt % args)

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    settings = get_settings()
    app = create_app(settings, start_background=True)
    httpd = make_server(settings.host, settings.port, app, server_class=ThreadingWSGIServer, handler_class=QuietHandler)
    print(f"ScopeLedger ({settings.env}) listening on http://{settings.host}:{settings.port}")
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
