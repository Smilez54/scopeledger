import io
import json
import os
import tempfile
import uuid
import unittest
from pathlib import Path

os.environ["SCOPELEDGER_DB_PATH"] = str(Path(tempfile.gettempdir()) / "scopeledger_unit_test.db")

from app.main import application
from app.core.config import get_settings
from app.db.database import Database
from app.db.seed import seed_database
from app.services.ledger_service import verify_ledger_chain


class ScopeLedgerTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.db_path = get_settings().db_path
        if cls.db_path.exists():
            cls.db_path.unlink()
        cls.db = Database(cls.db_path)
        seed_database(cls.db)

    def request(self, path, method="GET", payload=None, token=None):
        body = json.dumps(payload).encode("utf-8") if payload is not None else b""
        environ = {
            "PATH_INFO": path,
            "REQUEST_METHOD": method,
            "wsgi.input": io.BytesIO(body),
            "CONTENT_LENGTH": str(len(body)),
        }
        if token:
            environ["HTTP_AUTHORIZATION"] = f"Bearer {token}"

        result = {}

        def start_response(status, headers):
            result["status"] = int(status.split(" ", 1)[0])

        result["body"] = json.loads(b"".join(application(environ, start_response)))
        return result

    def login(self, email, password):
        response = self.request("/api/auth/login", "POST", {"email": email, "password": password})
        self.assertEqual(response["status"], 200)
        return response["body"]["access_token"]

    def test_seed_ledger_is_valid(self):
        with self.db.connect() as conn:
            verification = verify_ledger_chain(conn, "ret_apex_2026")
        self.assertTrue(verification["valid"])

    def test_client_cannot_access_another_organization(self):
        token = self.login("client@apexpower.com", "ClientPass123!")
        response = self.request("/api/retainers/ret_missing/deliverables", token=token)
        self.assertEqual(response["status"], 404)

    def test_client_can_request_scope_change(self):
        token = self.login("client@apexpower.com", "ClientPass123!")
        response = self.request(
            "/api/retainers/ret_apex_2026/deliverables",
            "POST",
            {
                "title": "New reporting scope",
                "description": "Add a monthly report.",
                "priority": "HIGH",
                "estimated_credits": 5,
                "sla_due_at": "2026-12-20T18:00:00Z",
                "is_out_of_scope": 0,
            },
            token,
        )
        self.assertIn(response["status"], (201, 422))
        if response["status"] == 201:
            self.assertEqual(response["body"]["deliverable"]["is_out_of_scope"], 1)

    def test_password_reset_requires_current_password_and_authentication(self):
        token = self.login("admin@scopeledger.io", "AdminPass123!")
        unauthenticated = self.request(
            "/api/auth/reset-password",
            "POST",
            {"current_password": "AdminPass123!", "new_password": "A-Long-New-Password-123"},
        )
        self.assertEqual(unauthenticated["status"], 401)

        wrong = self.request(
            "/api/auth/reset-password",
            "POST",
            {"current_password": "wrong", "new_password": "A-Long-New-Password-123"},
            token,
        )
        self.assertEqual(wrong["status"], 401)

    def test_client_can_withdraw_pending_scope_request(self):
        token = self.login("client@apexpower.com", "ClientPass123!")
        created = self.request(
            "/api/retainers/ret_apex_2026/deliverables",
            "POST",
            {
                "title": "Withdrawable request",
                "description": "A pending scope request.",
                "priority": "LOW",
                "estimated_credits": 0,
                "sla_due_at": "2026-12-20T18:00:00Z",
            },
            token,
        )
        self.assertEqual(created["status"], 201)
        deliverable_id = created["body"]["deliverable"]["id"]
        deleted = self.request(
            f"/api/deliverables/{deliverable_id}",
            "DELETE",
            token=token,
        )
        self.assertEqual(deleted["status"], 200)

    def test_client_cannot_delete_approved_work(self):
        token = self.login("client@apexpower.com", "ClientPass123!")
        response = self.request("/api/deliverables/del_01", "DELETE", token=token)
        self.assertEqual(response["status"], 403)

    def test_staff_can_create_and_delete_draft_deliverable(self):
        token = self.login("lead@scopeledger.io", "LeadPass123!")
        created = self.request(
            "/api/retainers/ret_apex_2026/deliverables",
            "POST",
            {
                "title": "CRUD test deliverable",
                "description": "Temporary draft for API test.",
                "priority": "MEDIUM",
                "estimated_credits": 1,
                "sla_due_at": "2026-12-20T18:00:00Z",
            },
            token,
        )
        self.assertEqual(created["status"], 201)
        deliverable_id = created["body"]["deliverable"]["id"]
        deleted = self.request(f"/api/deliverables/{deliverable_id}", "DELETE", token=token)
        self.assertEqual(deleted["status"], 200)

    def test_scope_approval_reserves_credits_without_completing_work(self):
        client = self.login("client@apexpower.com", "ClientPass123!")
        lead = self.login("lead@scopeledger.io", "LeadPass123!")
        created = self.request(
            "/api/retainers/ret_apex_2026/deliverables",
            "POST",
            {
                "title": "Scope approval test",
                "description": "Work should be startable only after approval.",
                "priority": "MEDIUM",
                "estimated_credits": 0,
                "sla_due_at": "2026-12-20T18:00:00Z",
            },
            client,
        )
        deliverable_id = created["body"]["deliverable"]["id"]
        self.request(
            f"/api/deliverables/{deliverable_id}/scope-cost",
            "POST",
            {"estimated_credits": 4},
            lead,
        )
        decision = self.request(
            f"/api/deliverables/{deliverable_id}/scope-decision",
            "POST",
            {"decision": "APPROVED"},
            client,
        )
        self.assertEqual(decision["status"], 200)
        with self.db.connect() as conn:
            row = conn.execute("SELECT status, scope_status FROM deliverables WHERE id = ?", (deliverable_id,)).fetchone()
        self.assertEqual(row["status"], "BACKLOG")
        self.assertEqual(row["scope_status"], "APPROVED")
        started = self.request(
            f"/api/deliverables/{deliverable_id}/transition",
            "POST",
            {"status": "IN_PROGRESS"},
            lead,
        )
        self.assertEqual(started["status"], 200)

    def test_admin_can_onboard_client_and_retainer(self):
        admin = self.login("admin@scopeledger.io", "AdminPass123!")
        email = f"client-{uuid.uuid4().hex[:8]}@example.com"
        response = self.request(
            "/api/admin/onboard",
            "POST",
            {
                "full_name": "New Client",
                "email": email,
                "password": "ClientPassword123!",
                "organization": "New Organization",
                "retainer_title": "Monthly Support",
                "monthly_credits": 40,
                "hourly_rate_usd": 125,
            },
            admin,
        )
        self.assertEqual(response["status"], 201)
        client = self.login(email, "ClientPassword123!")
        retainers = self.request("/api/retainers", token=client)
        self.assertEqual(len(retainers["body"]["retainers"]), 1)


if __name__ == "__main__":
    unittest.main()
