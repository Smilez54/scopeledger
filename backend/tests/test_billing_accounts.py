import unittest
from datetime import datetime, timedelta, timezone

from helpers import USERS, ApiTestCase

from app.services.billing_service import run_renewals
from app.services.sla_service import scan_sla, sla_view


class BillingTests(ApiTestCase):
    def test_renewal_expires_unused_credits_and_reallocates(self):
        later = datetime.now(timezone.utc) + timedelta(days=40)
        before = self.balance()
        self.assertEqual(run_renewals(self.ctx, later), 2)  # both seeded retainers rolled once
        types = [e["entry_type"] for e in self.ledger()["ledger_entries"]][-2:]
        self.assertEqual(types, ["EXPIRY", "ALLOCATION"])
        self.assertEqual(self.balance(), 120)
        self.assertTrue(self.ledger()["verification"]["valid"])
        self.assertEqual(run_renewals(self.ctx, later), 0)  # idempotent
        bill = self.get("client", f"/api/retainers/{self.apex}/billing")[1]["periods"]
        self.assertEqual([p["seq"] for p in bill], [1, 2])
        self.assertGreater(bill[0]["expired"], 0)
        self.assertEqual(bill[0]["debited"], 25)
        _ = before

    def test_rollover_policy_keeps_credits_up_to_cap(self):
        later = datetime.now(timezone.utc) + timedelta(days=40)
        run_renewals(self.ctx, later)
        self.assertEqual(self.balance(self.north), 60 + 15)  # cap 15 carried
        entries = [e["entry_type"] for e in self.ledger(self.north)["ledger_entries"]]
        self.assertIn("ROLLOVER", entries)
        self.assertTrue(self.ledger(self.north)["verification"]["valid"])

    def test_forecast_reflects_burn(self):
        r = self.get("admin", f"/api/retainers/{self.apex}")[1]["retainer"]
        self.assertGreater(r["burn_rate_per_day"], 0)
        self.assertIsNotNone(r["runway_days"])
        self.assertEqual(r["committed_credits"], 40 + 20 + 8)  # review + 2 in progress; backlog excluded

    def test_sla_scan_logs_breaches_once_on_ledger(self):
        far = datetime.now(timezone.utc) + timedelta(days=90)
        n = scan_sla(self.ctx, far)
        self.assertGreater(n, 0)
        count = lambda: sum(e["entry_type"] == "SLA_BREACH" for e in self.ledger()["ledger_entries"])
        first = count()
        self.assertGreater(first, 0)
        scan_sla(self.ctx, far)
        self.assertEqual(count(), first)
        self.assertTrue(self.ledger()["verification"]["valid"])
        self.assertTrue(any(n["kind"] == "SLA_BREACH" for n in self.get("client", "/api/notifications")[1]["notifications"]))

    def test_sla_states(self):
        d = self.deliverable_by_status("IN_PROGRESS")  # includes the 3-hour one
        states = {x["title"]: x["sla"]["state"] for x in self.deliverables() if x["status"] != "APPROVED"}
        self.assertEqual(states["Brand Guidelines PDF"], "AT_RISK")
        self.assertEqual(states["Automated SLA Response & Escalation Webhook"], "ON_TRACK")
        self.assertEqual(states["Real-time Client Request Portal & Intake Form"], "MET")  # submitted for review: clock stopped
        with self.raw_db() as db:
            row = db.execute("SELECT * FROM deliverables WHERE id = ?", (d["id"],)).fetchone()
        later = datetime.now(timezone.utc) + timedelta(days=60)
        self.assertEqual(sla_view(row, later)["delivery"]["state"], "BREACHED")

    def test_dashboard_surfaces_attention_and_pending(self):
        data = self.get("client", "/api/dashboard")[1]
        self.assertEqual(len(data["retainers"]), 1)
        self.assertEqual(data["sla_counts"]["AT_RISK"], 1)
        self.assertEqual(len(data["pending_scope_requests"]), 2)
        self.assertEqual(data["totals"]["awaiting_review"], 1)


class AccountTests(ApiTestCase):
    def test_onboarding_creates_invite_not_password(self):
        status, data = self.post("admin", "/api/admin/onboard", {
            "organization": "Globex", "retainer_title": "Globex Retainer", "monthly_credits": 80, "hourly_rate_usd": 140,
            "full_name": "Gina Globex", "email": "gina@globex.com", "overage_policy": "WARN"})
        self.assertEqual(status, 201, data)
        self.assertNotIn("password", str(data).lower().replace("set your password", ""))
        token = data["invite_url"].split("token=")[1]
        info = self.call("POST", "/api/invites/inspect", {"token": token})[1]
        self.assertEqual(info["organization"], "Globex")
        self.assertEqual(self.call("POST", "/api/invites/accept", {"token": token, "password": "weak"})[0], 422)
        self.assertEqual(self.call("POST", "/api/invites/accept", {"token": token, "password": "GlobexSecure#77"})[0], 201)
        self.assertEqual(self.call("POST", "/api/invites/accept", {"token": token, "password": "GlobexSecure#77"})[0], 422)
        login = self.call("POST", "/api/auth/login", {"email": "gina@globex.com", "password": "GlobexSecure#77"})
        self.assertEqual(login[0], 200)
        mine = self.call("GET", "/api/retainers", token=login[1]["access_token"])[1]["retainers"]
        self.assertEqual([r["org_name"] for r in mine], ["Globex"])
        self.assertEqual(self.post("lead", "/api/admin/onboard", {})[0], 403)

    def test_invite_additional_user_into_existing_org(self):
        orgs = self.get("admin", "/api/admin/organizations")[1]["organizations"]
        apex = next(o for o in orgs if o["name"] == "Apex Power")
        status, data = self.post("admin", "/api/admin/users/invite", {
            "email": "colleague@apexpower.com", "full_name": "Colleague", "role": "CLIENT", "org_id": apex["id"]})
        self.assertEqual(status, 201)
        self.assertEqual(self.post("admin", "/api/admin/users/invite", {
            "email": "colleague@apexpower.com", "full_name": "Dup", "role": "CLIENT", "org_id": apex["id"]})[0], 201)  # re-invite ok
        self.assertEqual(self.post("admin", "/api/admin/users/invite", {
            "email": USERS["lead"][0], "full_name": "Dup", "role": "LEAD"})[0], 409)
        self.assertEqual(self.post("admin", "/api/admin/users/invite", {
            "email": "x@y.com", "full_name": "No Org", "role": "CLIENT"})[0], 422)

    def test_admin_cannot_demote_or_deactivate_self_and_audit_records(self):
        me = self.get("admin", "/api/auth/me")[1]["user"]
        self.assertEqual(self.api("admin", "PATCH", f"/api/admin/users/{me['id']}", {"is_active": False})[0], 409)
        self.call("POST", "/api/auth/login", {"email": USERS["lead"][0], "password": "nope-nope-nope"})
        events = self.get("admin", "/api/admin/audit")[1]["events"]
        self.assertTrue(any(e["action"] == "auth.login_failed" for e in events))
        self.assertEqual(self.get("lead", "/api/admin/audit")[0], 403)

    def test_users_list_hides_system_actor_and_openapi_is_public(self):
        users = self.get("admin", "/api/admin/users")[1]["users"]
        self.assertFalse(any(u["email"] == "system@scopeledger.local" for u in users))
        status, spec, _ = self.call("GET", "/api/openapi.json")
        self.assertEqual(status, 200)
        self.assertIn("/api/retainers/{retainer_id}/ledger", spec["paths"])

    def test_session_probe_never_401s(self):
        self.assertEqual(self.call("GET", "/api/auth/session")[1], {"user": None})
        status, data = self.get("client", "/api/auth/session")
        self.assertEqual((status, data["user"]["role"]), (200, "CLIENT"))

    def test_system_actor_cannot_log_in(self):
        self.assertEqual(self.call("POST", "/api/auth/login",
                                   {"email": "system@scopeledger.local", "password": "!"})[0], 401)


if __name__ == "__main__":
    unittest.main()
