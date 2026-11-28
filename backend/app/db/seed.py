"""Bootstrap (always) and demo data (development only).

Demo data is created through the same service functions the API uses, so the
seeded ledger, sign-offs and SLA clocks are real and verifiable.
"""
import uuid
from datetime import datetime, timedelta, timezone

from app.core.context import AppContext
from app.core.security import hash_password
from app.services import workflow_service as wf
from app.services.account_service import ensure_organization, load_user, public_user
from app.services.billing_service import create_retainer, ensure_system_user
from app.services.ledger_service import utc_now

DEMO_PASSWORDS = {
    "admin@scopeledger.io": "AdminPass123!",
    "lead@scopeledger.io": "LeadPass123!",
    "client@apexpower.com": "ClientPass123!",
    "client@northwind.co": "ClientPass123!",
}


def bootstrap(ctx: AppContext) -> None:
    with ctx.db.transaction() as conn:
        ensure_system_user(conn)


def _user(ctx: AppContext, user_id: str) -> dict:
    with ctx.db.connect() as conn:
        return public_user(load_user(conn, user_id))


def seed_demo(ctx: AppContext) -> None:
    with ctx.db.connect() as conn:
        if conn.execute("SELECT COUNT(*) FROM users WHERE id != 'usr_system'").fetchone()[0] > 0:
            return

    now = datetime.now(timezone.utc)
    with ctx.db.transaction() as conn:
        apex = ensure_organization(conn, "Apex Power")
        north = ensure_organization(conn, "Northwind Studio")
        for uid, email, name, role, org in (
            ("usr_admin_01", "admin@scopeledger.io", "Aria Vance", "ADMIN", None),
            ("usr_lead_02", "lead@scopeledger.io", "Marcus Thorne", "LEAD", None),
            ("usr_client_03", "client@apexpower.com", "Sarah Jenkins", "CLIENT", apex),
            ("usr_client_04", "client@northwind.co", "David Reese", "CLIENT", north),
        ):
            conn.execute(
                "INSERT INTO users (id, email, full_name, role, org_id, password_hash, created_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
                (uid, email, name, role, org, hash_password(DEMO_PASSWORDS[email]), utc_now()),
            )
        apex_ret = create_retainer(
            ctx, conn, org_id=apex, title="Q4 2026 Digital Platform & Portal Retainer", monthly_credits=120,
            hourly_rate_usd=150, sla_response_hours=12, overage_policy="HARD_CAP", actor_id="usr_admin_01",
            start=now - timedelta(days=12),
        )
        north_ret = create_retainer(
            ctx, conn, org_id=north, title="Brand & Web Support Retainer", monthly_credits=60, hourly_rate_usd=120,
            sla_response_hours=24, overage_policy="BILL", rollover_policy="ROLLOVER", rollover_cap=15,
            actor_id="usr_admin_01", start=now - timedelta(days=5),
        )

    admin, lead = _user(ctx, "usr_admin_01"), _user(ctx, "usr_lead_02")
    client, north_client = _user(ctx, "usr_client_03"), _user(ctx, "usr_client_04")
    due = lambda **kw: (now + timedelta(**kw)).isoformat()  # noqa: E731

    def deliverable(retainer, title, desc, prio, est, due_at):
        return wf.create_deliverable(ctx, lead, retainer, title=title, description=desc, priority=prio,
                                     estimated_credits=est, sla_due_at=due_at)["id"]

    d1 = deliverable(apex_ret, "Design System & Monochrome Token Refresh",
                     "Implement the strict monochrome palette and Inter typography system across all primary views.",
                     "HIGH", 25, due(days=2))
    wf.transition_deliverable(ctx, lead, d1, "IN_PROGRESS")
    for hours, note in ((9, "Token audit and palette"), (10, "Type scale and components"), (6, "QA across breakpoints")):
        wf.log_time(ctx, lead, d1, hours=hours, note=note, logged_on=now.date().isoformat())
    wf.transition_deliverable(ctx, lead, d1, "IN_REVIEW")
    wf.transition_deliverable(ctx, client, d1, "APPROVED")

    d2 = deliverable(apex_ret, "Real-time Client Request Portal & Intake Form",
                     "Secure portal for clients to submit change requests, track status transitions and review audit logs.",
                     "CRITICAL", 40, due(days=3))
    wf.transition_deliverable(ctx, lead, d2, "IN_PROGRESS")
    wf.log_time(ctx, lead, d2, hours=18, note="Intake form and validation", logged_on=now.date().isoformat())
    wf.log_time(ctx, lead, d2, hours=14, note="Status timeline and audit view", logged_on=now.date().isoformat())
    wf.transition_deliverable(ctx, lead, d2, "IN_REVIEW")

    d3 = deliverable(apex_ret, "Automated SLA Response & Escalation Webhook",
                     "Background notification triggers when deliverable reviews approach SLA breach thresholds.",
                     "MEDIUM", 20, due(days=10))
    wf.transition_deliverable(ctx, lead, d3, "IN_PROGRESS")
    wf.log_time(ctx, lead, d3, hours=6, note="Webhook scaffolding", logged_on=now.date().isoformat())
    wf.add_comment(ctx, lead, d3, "Escalation thresholds drafted: 75% and 90% of the delivery window.")

    d5 = deliverable(apex_ret, "Brand Guidelines PDF", "Export the refreshed design system as a shareable PDF.", "HIGH", 8,
                     due(hours=3))
    wf.transition_deliverable(ctx, lead, d5, "IN_PROGRESS")
    deliverable(apex_ret, "Quarterly Analytics Dashboard", "Executive dashboard for retainer burn and delivery metrics.",
                "LOW", 15, due(days=14))

    wf.create_scope_request(ctx, lead, apex_ret, title="Multi-currency invoicing module",
                            description="Add GBP/EUR invoicing with automatic FX snapshots on sign-off.", priority="MEDIUM",
                            estimated_credits=18, sla_due_at=due(days=20))
    wf.create_scope_request(ctx, client, apex_ret, title="CSV export for all reports",
                            description="We need CSV exports on every report table for our finance team.", priority="LOW",
                            estimated_credits=None, sla_due_at=None)

    n1 = wf.create_deliverable(ctx, lead, north_ret, title="Homepage Hero Refresh",
                               description="New hero section with motion study.", priority="MEDIUM",
                               estimated_credits=12, sla_due_at=due(days=6))["id"]
    wf.transition_deliverable(ctx, lead, n1, "IN_PROGRESS")
    _ = north_client, admin
