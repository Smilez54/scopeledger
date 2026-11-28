"""Shared test harness: a throw-away app per test, driven through the real WSGI callable."""
import io
import json
import os
import shutil
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.core import security  # noqa: E402

security.PBKDF2_ITERATIONS = 1000  # keep the suite fast; production uses 310k

from app.core.config import get_settings  # noqa: E402
from app.main import create_app  # noqa: E402

USERS = {
    "admin": ("admin@scopeledger.io", "AdminPass123!"),
    "lead": ("lead@scopeledger.io", "LeadPass123!"),
    "client": ("client@apexpower.com", "ClientPass123!"),
    "other": ("client@northwind.co", "ClientPass123!"),
}


class ApiTestCase(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.mkdtemp(prefix="sl_test_")
        os.environ["SCOPELEDGER_DB_PATH"] = os.path.join(self.tmp, "t.db")
        os.environ["SCOPELEDGER_ENV"] = "development"
        os.environ["SCOPELEDGER_SEED_DEMO"] = "true"
        os.environ["SCOPELEDGER_JOBS_ENABLED"] = "false"
        self.settings = get_settings()
        self.app = create_app(self.settings)
        self.ctx = self.app.ctx
        self.tokens: dict = {}
        r = self.get("admin", "/api/retainers")[1]["retainers"]
        self.apex = next(x for x in r if x["org_name"] == "Apex Power")["id"]
        self.north = next(x for x in r if x["org_name"] == "Northwind Studio")["id"]

    def tearDown(self) -> None:
        shutil.rmtree(self.tmp, ignore_errors=True)

    # -- low-level ----------------------------------------------------------
    def raw(self, method, path, body=None, headers=None, token=None, ip="10.0.0.1"):
        data = b"" if body is None else (body if isinstance(body, bytes) else json.dumps(body).encode())
        env = {
            "REQUEST_METHOD": method, "PATH_INFO": path.split("?")[0],
            "QUERY_STRING": path.split("?", 1)[1] if "?" in path else "",
            "CONTENT_LENGTH": str(len(data)), "wsgi.input": io.BytesIO(data), "REMOTE_ADDR": ip,
        }
        if token:
            env["HTTP_AUTHORIZATION"] = f"Bearer {token}"
        for k, val in (headers or {}).items():
            env["HTTP_" + k.upper().replace("-", "_")] = val
        out = {}

        def start_response(status, hdrs):
            out["status"], out["headers"] = int(status.split()[0]), hdrs

        payload = b"".join(self.app(env, start_response))
        return out["status"], payload, out["headers"]

    def call(self, method, path, body=None, *, token=None, headers=None, ip="10.0.0.1"):
        status, payload, hdrs = self.raw(method, path, body, headers, token, ip)
        try:
            return status, json.loads(payload), hdrs
        except ValueError:
            return status, payload, hdrs

    # -- role helpers ---------------------------------------------------------
    def token(self, role: str) -> str:
        if role not in self.tokens:
            email, pw = USERS[role]
            status, data, _ = self.call("POST", "/api/auth/login", {"email": email, "password": pw})
            assert status == 200, data
            self.tokens[role] = data["access_token"]
        return self.tokens[role]

    def api(self, role, method, path, body=None):
        status, data, _ = self.call(method, path, body, token=self.token(role))
        return status, data

    def get(self, role, path):
        return self.api(role, "GET", path)

    def post(self, role, path, body=None):
        return self.api(role, "POST", path, body or {})

    # -- domain helpers -------------------------------------------------------
    def deliverables(self, retainer=None):
        return self.get("admin", f"/api/retainers/{retainer or self.apex}/deliverables")[1]["deliverables"]

    def deliverable_by_status(self, status, retainer=None):
        return next(d for d in self.deliverables(retainer) if d["status"] == status)

    def ledger(self, retainer=None, role="admin"):
        return self.get(role, f"/api/retainers/{retainer or self.apex}/ledger?limit=1000")[1]

    def balance(self, retainer=None):
        return self.get("admin", f"/api/retainers/{retainer or self.apex}")[1]["retainer"]["credit_balance"]

    def new_deliverable(self, retainer=None, credits=5.0, days=5):
        from datetime import datetime, timedelta, timezone
        due = (datetime.now(timezone.utc) + timedelta(days=days)).isoformat()
        status, data = self.post("lead", f"/api/retainers/{retainer or self.apex}/deliverables", {
            "title": "Test deliverable", "description": "Desc", "priority": "MEDIUM",
            "estimated_credits": credits, "sla_due_at": due})
        assert status == 201, data
        return data["deliverable"]["id"]

    def run_to_review(self, did, hours=None, role="lead"):
        assert self.post(role, f"/api/deliverables/{did}/transition", {"status": "IN_PROGRESS"})[0] == 200
        remaining = hours or 0
        while remaining > 0:  # the API caps a single entry at 24h
            chunk = min(24, remaining)
            assert self.post(role, f"/api/deliverables/{did}/time", {"hours": chunk})[0] == 201
            remaining -= chunk
        status, data = self.post(role, f"/api/deliverables/{did}/transition", {"status": "IN_REVIEW"})
        assert status == 200, data
        return data["deliverable"]

    def raw_db(self):
        """Context manager yielding a direct sqlite connection (commits and closes on exit)."""
        import sqlite3
        from contextlib import contextmanager

        @contextmanager
        def cm():
            conn = sqlite3.connect(self.settings.db_path)
            conn.row_factory = sqlite3.Row
            try:
                yield conn
                conn.commit()
            finally:
                conn.close()
        return cm()
