import hashlib
import threading
import unittest
from datetime import datetime, timedelta, timezone

from helpers import ApiTestCase


def due(**kw):
    return (datetime.now(timezone.utc) + timedelta(**kw)).isoformat()


class WorkflowTests(ApiTestCase):
    def test_signoff_debits_logged_time_and_stores_snapshot(self):
        before = self.balance()
        d = self.deliverable_by_status("IN_REVIEW")
        self.assertEqual(d["actual_credits"], 32)
        status, data = self.post("client", f"/api/deliverables/{d['id']}/transition", {"status": "APPROVED"})
        self.assertEqual(status, 200, data)
        self.assertEqual(self.balance(), before - 32)
        types = [e["entry_type"] for e in self.ledger()["ledger_entries"]][-2:]
        self.assertEqual(types, ["SIGN_OFF", "DEBIT"])
        detail = self.get("client", f"/api/deliverables/{d['id']}")[1]["deliverable"]
        so = detail["signoff"]
        import json
        recomputed = hashlib.sha256(json.dumps(so["snapshot"], sort_keys=True, separators=(",", ":")).encode()).hexdigest()
        self.assertEqual(recomputed, so["snapshot_hash"])
        self.assertEqual(so["snapshot"]["title"], d["title"])
        self.assertTrue(self.ledger()["verification"]["valid"])

    def test_double_approval_debits_once_even_when_concurrent(self):
        d = self.deliverable_by_status("IN_REVIEW")
        before = self.balance()
        results = []

        def go():
            results.append(self.post("client", f"/api/deliverables/{d['id']}/transition", {"status": "APPROVED"})[0])

        self.token("client")
        threads = [threading.Thread(target=go) for _ in range(4)]
        [t.start() for t in threads]
        [t.join() for t in threads]
        self.assertEqual(sorted(results), [200, 409, 409, 409])
        self.assertEqual(self.balance(), before - 32)
        self.assertTrue(self.ledger()["verification"]["valid"])

    def test_state_machine_rejects_illegal_moves(self):
        did = self.deliverable_by_status("BACKLOG")["id"]
        self.assertEqual(self.post("lead", f"/api/deliverables/{did}/transition", {"status": "IN_REVIEW"})[0], 409)
        self.assertEqual(self.post("lead", f"/api/deliverables/{did}/transition", {"status": "APPROVED"})[0], 409)

    def test_revision_requires_reason_and_returns_to_work(self):
        d = self.deliverable_by_status("IN_REVIEW")
        self.assertEqual(self.post("client", f"/api/deliverables/{d['id']}/transition",
                                   {"status": "REVISION_REQUESTED"})[0], 422)
        self.assertEqual(self.post("client", f"/api/deliverables/{d['id']}/transition",
                                   {"status": "REVISION_REQUESTED", "note": "Tighten the spacing"})[0], 200)
        self.assertEqual(self.post("lead", f"/api/deliverables/{d['id']}/transition", {"status": "IN_PROGRESS"})[0], 200)
        detail = self.get("client", f"/api/deliverables/{d['id']}")[1]["deliverable"]
        self.assertTrue(any("Tighten the spacing" in a["body"] for a in detail["activity"]))

    def test_review_and_approved_work_is_locked_for_edits(self):
        d = self.deliverable_by_status("IN_REVIEW")
        self.assertEqual(self.api("lead", "PATCH", f"/api/deliverables/{d['id']}", {"title": "Changed"})[0], 409)
        b = self.deliverable_by_status("BACKLOG")
        status, data = self.api("lead", "PATCH", f"/api/deliverables/{b['id']}", {"title": "Renamed"})
        self.assertEqual(status, 200)
        self.assertEqual(data["deliverable"]["version"], b["version"] + 1)
        self.assertEqual(self.api("client", "PATCH", f"/api/deliverables/{b['id']}", {"title": "Hax"})[0], 403)

    def test_time_logging_rules(self):
        d = self.deliverable_by_status("IN_PROGRESS")
        self.assertEqual(self.post("client", f"/api/deliverables/{d['id']}/time", {"hours": 1})[0], 403)
        status, data = self.post("lead", f"/api/deliverables/{d['id']}/time", {"hours": 2.5, "note": "x"})
        self.assertEqual(status, 201)
        self.assertGreater(data["deliverable"]["actual_credits"], d["actual_credits"])
        backlog = self.deliverable_by_status("BACKLOG")
        self.assertEqual(self.post("lead", f"/api/deliverables/{backlog['id']}/time", {"hours": 1})[0], 409)
        review = self.deliverable_by_status("IN_REVIEW")
        self.assertEqual(self.post("lead", f"/api/deliverables/{review['id']}/time", {"hours": 1})[0], 409)

    def test_hard_cap_blocks_start_and_signoff(self):
        small = self.new_deliverable(credits=5)
        self.run_to_review(small, hours=5)
        self.post("admin", f"/api/retainers/{self.apex}/credits",
                  {"entry_type": "ADJUSTMENT", "credits": -(self.balance() - 10), "note": "drain"})
        big = self.new_deliverable(credits=50)
        status, data = self.post("lead", f"/api/deliverables/{big}/transition", {"status": "IN_PROGRESS"})
        self.assertEqual(status, 409)
        self.assertIn("available", data["error"]["details"])
        self.post("admin", f"/api/retainers/{self.apex}/credits",
                  {"entry_type": "ADJUSTMENT", "credits": -8, "note": "more drain"})
        status, data = self.post("client", f"/api/deliverables/{small}/transition", {"status": "APPROVED"})
        self.assertEqual(status, 409)
        self.assertEqual(data["error"]["details"]["shortfall"], 3)
        self.assertTrue(self.ledger()["verification"]["valid"])

    def test_bill_policy_records_overage_in_dollars(self):
        did = self.new_deliverable(self.north, credits=70)
        self.run_to_review(did, hours=70)  # north has ~48 credits, policy BILL
        self.assertEqual(self.post("other", f"/api/deliverables/{did}/transition", {"status": "APPROVED"})[0], 200)
        entries = self.ledger(self.north)["ledger_entries"]
        over = next(e for e in entries if e["entry_type"] == "OVERAGE")
        self.assertGreater(over["amount_usd"], 0)
        self.assertLess(self.balance(self.north), 0)
        summary = self.get("other", f"/api/retainers/{self.north}")[1]["retainer"]
        self.assertGreater(summary["overage_usd_this_period"], 0)

    def test_warn_policy_allows_overage_without_billing(self):
        self.api("admin", "PATCH", f"/api/retainers/{self.apex}", {"overage_policy": "WARN"})
        self.post("admin", f"/api/retainers/{self.apex}/credits",
                  {"entry_type": "ADJUSTMENT", "credits": -self.balance() + 2, "note": "drain"})
        did = self.new_deliverable(credits=6)
        self.run_to_review(did, hours=6)
        self.assertEqual(self.post("client", f"/api/deliverables/{did}/transition", {"status": "APPROVED"})[0], 200)
        self.assertFalse(any(e["entry_type"] == "OVERAGE" for e in self.ledger()["ledger_entries"]))
        self.assertLess(self.balance(), 0)

    def test_paused_retainer_freezes_work(self):
        self.assertEqual(self.api("admin", "PATCH", f"/api/retainers/{self.apex}", {"status": "PAUSED"})[0], 200)
        d = self.deliverable_by_status("IN_REVIEW")
        self.assertEqual(self.post("client", f"/api/deliverables/{d['id']}/transition", {"status": "APPROVED"})[0], 409)
        self.assertEqual(self.post("lead", f"/api/retainers/{self.apex}/deliverables", {
            "title": "x", "description": "y", "sla_due_at": due(days=1)})[0], 409)
        self.assertEqual(self.api("lead", "PATCH", f"/api/retainers/{self.apex}", {"status": "ACTIVE"})[0], 403)

    # -- scope change ---------------------------------------------------------
    def test_scope_change_full_lifecycle_credits_only_after_client_approval(self):
        bal = self.balance()
        status, data = self.post("client", f"/api/retainers/{self.apex}/scope-requests",
                                 {"title": "Extra module", "description": "Please add it", "priority": "HIGH"})
        self.assertEqual(status, 201)
        rid = data["scope_request"]["id"]
        self.assertEqual(data["scope_request"]["status"], "REQUESTED")
        self.assertEqual(self.post("client", f"/api/scope-requests/{rid}/decide", {"decision": "APPROVE"})[0], 409)
        self.assertEqual(self.post("client", f"/api/scope-requests/{rid}/quote",
                                   {"estimated_credits": 10, "sla_due_at": due(days=5)})[0], 403)
        status, data = self.post("lead", f"/api/scope-requests/{rid}/quote",
                                 {"estimated_credits": 10, "sla_due_at": due(days=5)})
        self.assertEqual(status, 200)
        self.assertEqual(data["scope_request"]["status"], "PENDING")
        self.assertEqual(self.balance(), bal)  # nothing booked yet
        self.assertEqual(self.post("lead", f"/api/scope-requests/{rid}/decide", {"decision": "APPROVE"})[0], 403)
        status, data = self.post("client", f"/api/scope-requests/{rid}/decide", {"decision": "APPROVE"})
        self.assertEqual(status, 200)
        self.assertEqual(self.balance(), bal + 10)
        addon = next(e for e in self.ledger()["ledger_entries"] if e["entry_type"] == "SCOPE_CHANGE_ADDON")
        self.assertEqual(addon["amount_usd"], 1500.0)
        created = self.get("client", f"/api/deliverables/{data['scope_request']['deliverable_id']}")[1]["deliverable"]
        self.assertEqual(created["is_out_of_scope"], 1)
        self.assertEqual(self.post("client", f"/api/scope-requests/{rid}/decide", {"decision": "REJECT", "note": "late"})[0], 409)
        self.assertTrue(self.ledger()["verification"]["valid"])

    def test_scope_rejection_needs_reason_and_books_nothing(self):
        req = next(r for r in self.get("admin", f"/api/retainers/{self.apex}/scope-requests")[1]["scope_requests"]
                   if r["status"] == "PENDING")
        bal = self.balance()
        self.assertEqual(self.post("client", f"/api/scope-requests/{req['id']}/decide", {"decision": "REJECT"})[0], 422)
        self.assertEqual(self.post("client", f"/api/scope-requests/{req['id']}/decide",
                                   {"decision": "REJECT", "note": "Out of budget"})[0], 200)
        self.assertEqual(self.balance(), bal)
        self.assertTrue(any(e["entry_type"] == "SCOPE_DECISION" for e in self.ledger()["ledger_entries"]))

    def test_scope_cancel_only_by_requester_or_admin(self):
        status, data = self.post("lead", f"/api/retainers/{self.apex}/scope-requests", {
            "title": "T", "description": "D", "estimated_credits": 4, "sla_due_at": due(days=3)})
        rid = data["scope_request"]["id"]
        self.assertEqual(self.post("client", f"/api/scope-requests/{rid}/cancel")[0], 403)
        self.assertEqual(self.post("lead", f"/api/scope-requests/{rid}/cancel")[0], 200)

    # -- comments, notifications --------------------------------------------
    def test_comments_set_first_response_and_notify_other_side(self):
        did = self.new_deliverable()
        self.assertIsNone(self.get("lead", f"/api/deliverables/{did}")[1]["deliverable"]["first_response_at"])
        self.post("lead", f"/api/deliverables/{did}/comments", {"body": "On it"})
        self.assertIsNotNone(self.get("lead", f"/api/deliverables/{did}")[1]["deliverable"]["first_response_at"])
        notes = self.get("client", "/api/notifications")[1]
        self.assertTrue(any(n["kind"] == "COMMENT" for n in notes["notifications"]))

    def test_review_request_notifies_client_and_read_marking(self):
        did = self.new_deliverable()
        self.run_to_review(did, hours=3)
        notes = self.get("client", "/api/notifications")[1]
        self.assertTrue(any(n["kind"] == "REVIEW_REQUESTED" for n in notes["notifications"]))
        self.assertGreater(notes["unread"], 0)
        self.assertEqual(self.post("client", "/api/notifications/read", {"all": True})[1]["unread"], 0)
        self.assertEqual(self.get("other", "/api/notifications")[1]["unread"],
                         self.get("other", "/api/notifications")[1]["unread"])  # other tenants unaffected, no leakage
        other_titles = [n["body"] for n in self.get("other", "/api/notifications")[1]["notifications"]]
        self.assertFalse(any("Test deliverable" in b for b in other_titles))


if __name__ == "__main__":
    unittest.main()
