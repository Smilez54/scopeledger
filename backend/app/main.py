import json
import sys
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parents[1]
if str(BASE_DIR) not in sys.path:
    sys.path.insert(0, str(BASE_DIR))

from app.core.config import get_settings
from app.core.errors import AppError
from app.db.database import Database
from app.db.seed import seed_database
from app.routes.api import handle_api_request


def application(environ: dict, start_response) -> list[bytes]:
    settings = get_settings()
    environ["scopeledger.settings"] = settings
    db = Database(settings.db_path)
    seed_database(db)

    path = environ.get("PATH_INFO", "/")
    method = environ.get("REQUEST_METHOD", "GET")
    origin = environ.get("HTTP_ORIGIN", "")

    cors_headers = [
        ("Access-Control-Allow-Origin", origin if origin in settings.cors_origins else settings.cors_origins[0]),
        ("Access-Control-Allow-Methods", "GET, POST, PUT, DELETE, OPTIONS"),
        ("Access-Control-Allow-Headers", "Authorization, Content-Type, X-Requested-With"),
        ("Access-Control-Allow-Credentials", "true"),
    ]

    if method == "OPTIONS":
        start_response("204 No Content", cors_headers + [("Content-Length", "0")])
        return [b""]

    try:
        if path.startswith("/api/"):
            status_code, headers, payload = handle_api_request(environ, db, path, method)
            body_bytes = json.dumps(payload).encode("utf-8")
            all_headers = cors_headers + list(headers.items()) + [("Content-Length", str(len(body_bytes)))]
            status_str = {200: "200 OK", 201: "201 Created", 204: "204 No Content"}.get(status_code, f"{status_code} OK")
            start_response(status_str, all_headers)
            return [body_bytes]
        else:
            frontend_dir = settings.frontend_dir
            rel_path = path.lstrip("/")
            if not rel_path or rel_path == "":
                rel_path = "index.html"
            file_path = (frontend_dir / rel_path).resolve()
            if not file_path.is_relative_to(frontend_dir.resolve()) or not file_path.is_file():
                file_path = frontend_dir / "index.html"

            content_type = "text/html; charset=utf-8"
            if file_path.suffix == ".css":
                content_type = "text/css; charset=utf-8"
            elif file_path.suffix in (".js", ".mjs"):
                content_type = "application/javascript; charset=utf-8"
            elif file_path.suffix == ".json":
                content_type = "application/json; charset=utf-8"

            body_bytes = file_path.read_bytes()
            all_headers = cors_headers + [
                ("Content-Type", content_type),
                ("Content-Length", str(len(body_bytes))),
            ]
            start_response("200 OK", all_headers)
            return [body_bytes]

    except AppError as err:
        body_bytes = json.dumps({"error": {"code": err.code, "message": err.message, "details": err.details}}).encode("utf-8")
        all_headers = cors_headers + [
            ("Content-Type", "application/json; charset=utf-8"),
            ("Content-Length", str(len(body_bytes))),
        ]
        start_response(str(err.status_code) + " Error", all_headers)
        return [body_bytes]
    except Exception as exc:
        err_payload = {"error": {"code": "INTERNAL_SERVER_ERROR", "message": str(exc)}}
        body_bytes = json.dumps(err_payload).encode("utf-8")
        all_headers = cors_headers + [
            ("Content-Type", "application/json; charset=utf-8"),
            ("Content-Length", str(len(body_bytes))),
        ]
        start_response("500 Internal Server Error", all_headers)
        return [body_bytes]


if __name__ == "__main__":
    from wsgiref.simple_server import make_server
    settings = get_settings()
    db = Database(settings.db_path)
    seed_database(db)
    print(f"Starting ScopeLedger server on http://{settings.host}:{settings.port} ...")
    httpd = make_server(settings.host, settings.port, application)
    httpd.serve_forever()