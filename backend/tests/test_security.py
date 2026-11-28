import json
import unittest

from helpers import USERS, ApiTestCase


class SecurityTests(ApiTestCase):
    def test_unauthenticated_reset_is_closed(self):
        status, data, _ = self.call("POST", "/api/auth/reset-password",
                                    {"email": USERS["admin"][0], "new_password": "Hijacked123!"})
        self.assertEqual(status, 422)
        self.assertEqual(self.call("POST", "/api/auth/login",
                                   {"email": USERS["admin"][0], "password": USERS["admin"][1]})[0], 200)

    def test_reset_flow_single_use_token_no_enumeration(self):
        known = self.call("POST", "/api/auth/forgot-password", {"email": USERS["client"][0]})
        unknown = self.call("POST", "/api/auth/forgot-password", {"email": "nobody@example.com"})
        self.assertEqual(known[0], unknown[0])
        self.assertEqual(known[1], unknown[1])
        with self.raw_db() as db:
            rows = db.execute("SELECT * FROM email_outbox WHERE subject LIKE '%Reset%'").fetchall()
        self.assertEqual(len(rows), 1)
        token = rows[0]["body"].split("token=")[1].split()[0]
        ok = self.call("POST", "/api/auth/reset-password", {"token": token, "new_password": "BrandNewPass9!"})
        self.assertEqual(ok[0], 200)
        again = self.call("POST", "/api/auth/reset-password", {"token": token, "new_password": "AnotherPass9!"})
        self.assertEqual(again[0], 422)
        self.assertEqual(self.call("POST", "/api/auth/login",
                                   {"email": USERS["client"][0], "password": "BrandNewPass9!"})[0], 200)

    def test_cross_tenant_isolation(self):
        d = self.deliverable_by_status("IN_REVIEW")
        self.assertEqual(self.get("other", f"/api/retainers/{self.apex}")[0], 404)
        self.assertEqual(self.get("other", f"/api/retainers/{self.apex}/ledger")[0], 404)
        self.assertEqual(self.get("other", f"/api/deliverables/{d['id']}")[0], 404)
        self.assertEqual(self.post("other", f"/api/deliverables/{d['id']}/transition", {"status": "APPROVED"})[0], 404)
        req = self.get("admin", f"/api/retainers/{self.apex}/scope-requests")[1]["scope_requests"][0]
        self.assertEqual(self.post("other", f"/api/scope-requests/{req['id']}/decide", {"decision": "APPROVE"})[0], 404)
        listed = self.get("other", "/api/retainers")[1]["retainers"]
        self.assertEqual([r["id"] for r in listed], [self.north])

    def test_client_cannot_set_credits_or_drive_delivery(self):
        d = self.deliverable_by_status("IN_REVIEW")
        status, data = self.post("client", f"/api/deliverables/{d['id']}/transition",
                                 {"status": "APPROVED", "actual_credits": 0})
        self.assertEqual(status, 403)
        backlog = self.deliverable_by_status("BACKLOG")
        self.assertEqual(self.post("client", f"/api/deliverables/{backlog['id']}/transition", {"status": "IN_PROGRESS"})[0], 403)
        self.assertEqual(self.post("lead", f"/api/deliverables/{d['id']}/transition", {"status": "APPROVED"})[0], 403)

    def test_login_rate_limit_and_generic_error(self):
        codes = [self.call("POST", "/api/auth/login", {"email": USERS["client"][0], "password": "wrong-password"})[0]
                 for _ in range(7)]
        self.assertEqual(codes[:5], [401] * 5)
        self.assertEqual(codes[5], 429)
        status, data, hdrs = self.call("POST", "/api/auth/login", {"email": "ghost@x.com", "password": "x"}, ip="9.9.9.9")
        self.assertEqual(status, 401)
        self.assertEqual(data["error"]["message"], "Invalid email or password.")

    def test_password_policy(self):
        self.assertEqual(self.post("client", "/api/auth/change-password",
                                   {"current_password": USERS["client"][1], "new_password": "short"})[0], 422)
        self.assertEqual(self.post("client", "/api/auth/change-password",
                                   {"current_password": USERS["client"][1], "new_password": "password123"})[0], 422)

    def test_password_change_revokes_sessions(self):
        tok = self.token("client")
        self.assertEqual(self.post("client", "/api/auth/change-password",
                                   {"current_password": USERS["client"][1], "new_password": "Different#Pass42"})[0], 200)
        self.assertEqual(self.call("GET", "/api/auth/me", token=tok)[0], 401)

    def test_deactivated_user_loses_access_immediately(self):
        users = self.get("admin", "/api/admin/users")[1]["users"]
        uid = next(u["id"] for u in users if u["email"] == USERS["client"][0])
        self.token("client")
        self.assertEqual(self.api("admin", "PATCH", f"/api/admin/users/{uid}", {"is_active": False})[0], 200)
        self.assertEqual(self.get("client", "/api/auth/me")[0], 401)

    def test_cookie_sessions_require_csrf_header(self):
        status, data, hdrs = self.call("POST", "/api/auth/login", {"email": USERS["lead"][0], "password": USERS["lead"][1]})
        cookie = next(v for k, v in hdrs if k == "Set-Cookie")
        self.assertIn("HttpOnly", cookie)
        self.assertIn("SameSite=Strict", cookie)
        sess = cookie.split(";")[0]
        path = f"/api/deliverables/{self.deliverable_by_status('BACKLOG')['id']}/comments"
        self.assertEqual(self.call("POST", path, {"body": "hi"}, headers={"Cookie": sess})[0], 403)
        self.assertEqual(self.call("POST", path, {"body": "hi"},
                                   headers={"Cookie": sess, "X-Requested-With": "ScopeLedger"})[0], 201)
        self.assertEqual(self.call("GET", "/api/auth/me", headers={"Cookie": sess})[0], 200)

    def test_headers_cors_and_error_hygiene(self):
        _, _, hdrs = self.call("GET", "/api/health")
        h = dict(hdrs)
        self.assertIn("default-src 'self'", h["Content-Security-Policy"])
        self.assertEqual(h["X-Content-Type-Options"], "nosniff")
        self.assertEqual(h["X-Frame-Options"], "DENY")
        _, _, evil = self.call("GET", "/api/health", headers={"Origin": "https://evil.example"})
        self.assertNotIn("Access-Control-Allow-Origin", dict(evil))
        self.assertEqual(self.raw("OPTIONS", "/api/health", headers={"Origin": "https://evil.example"})[0], 403)

    def test_input_validation_never_500(self):
        did = self.deliverable_by_status("BACKLOG")["id"]
        t = self.token("lead")
        bad_bodies = [
            ("POST", f"/api/retainers/{self.apex}/deliverables", b"[1,2]"),
            ("POST", f"/api/retainers/{self.apex}/deliverables", b"{not json"),
            ("POST", f"/api/retainers/{self.apex}/deliverables",
             {"title": "x", "description": "y", "priority": "URGENT", "sla_due_at": "2030-01-01T00:00:00Z"}),
            ("POST", f"/api/retainers/{self.apex}/deliverables",
             {"title": "x", "description": "y", "estimated_credits": "NaN", "sla_due_at": "2030-01-01T00:00:00Z"}),
            ("POST", f"/api/retainers/{self.apex}/deliverables",
             {"title": "x", "description": "y", "estimated_credits": -5, "sla_due_at": "2030-01-01T00:00:00Z"}),
            ("POST", f"/api/retainers/{self.apex}/deliverables",
             {"title": "x", "description": "y", "sla_due_at": "not-a-date"}),
            ("POST", "/api/retainers/ret_missing/deliverables",
             {"title": "x", "description": "y", "sla_due_at": "2030-01-01T00:00:00Z"}),
            ("POST", f"/api/deliverables/{did}/transition", {"status": "DONE"}),
            ("POST", f"/api/deliverables/{did}/time", {"hours": 99}),
        ]
        for method, path, body in bad_bodies:
            status, data, _ = self.call(method, path, body, token=t)
            self.assertIn(status, (404, 409, 422), (path, body, status, data))

    def test_out_of_scope_cannot_bypass_client_approval(self):
        status, data = self.post("lead", f"/api/retainers/{self.apex}/deliverables", {
            "title": "Sneaky", "description": "x", "sla_due_at": "2030-01-01T00:00:00Z", "is_out_of_scope": True})
        self.assertEqual(status, 422)

    def test_attachments_are_forced_downloads_and_size_limited(self):
        import base64
        did = self.deliverable_by_status("BACKLOG")["id"]
        payload = base64.b64encode(b"<script>alert(1)</script>").decode()
        status, data = self.post("lead", f"/api/deliverables/{did}/attachments",
                                 {"filename": "../../evil.html", "mime": "text/html", "data": payload})
        self.assertEqual(status, 201)
        self.assertNotIn("/", data["attachment"]["filename"])
        s, body, hdrs = self.call("GET", f"/api/attachments/{data['attachment']['id']}", token=self.token("client"))
        h = dict(hdrs)
        self.assertEqual(h["Content-Type"], "application/octet-stream")
        self.assertTrue(h["Content-Disposition"].startswith("attachment"))
        big = base64.b64encode(b"x" * (self.settings.max_upload_bytes + 1)).decode()
        self.assertEqual(self.post("lead", f"/api/deliverables/{did}/attachments",
                                   {"filename": "big.bin", "data": big})[0], 422)
        self.assertEqual(self.get("other", f"/api/attachments/{data['attachment']['id']}")[0], 404)

    def test_static_server_blocks_traversal(self):
        for p in ("/../../etc/passwd", "/..%2f..%2fetc/passwd", "/missing.js"):
            status, body, _ = self.raw("GET", p)
            self.assertNotIn(b"root:", body)
            self.assertIn(status, (200, 404))

    def test_production_requires_real_secret(self):
        import os
        from app.core.config import get_settings
        old = dict(os.environ)
        try:
            os.environ["SCOPELEDGER_ENV"] = "production"
            os.environ.pop("SCOPELEDGER_SECRET_KEY", None)
            with self.assertRaises(RuntimeError):
                get_settings()
        finally:
            os.environ.clear()
            os.environ.update(old)


if __name__ == "__main__":
    unittest.main()
