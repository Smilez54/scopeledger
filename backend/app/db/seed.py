import uuid
from app.core.security import hash_password
from app.db.database import Database
from app.services.ledger_service import append_ledger_entry, utc_now


def seed_database(db: Database) -> None:
    with db.connect() as conn:
        user_count = conn.execute("SELECT COUNT(*) FROM users").fetchone()[0]
        if user_count > 0:
            return  # already seeded

        now = utc_now()
        admin_id = "usr_admin_01"
        lead_id = "usr_lead_02"
        client_id = "usr_client_03"

        users = [
            (admin_id, "admin@scopeledger.io", "Aria Vance", "ADMIN", "Studio Internal", hash_password("AdminPass123!"), now),
            (lead_id, "lead@scopeledger.io", "Marcus Thorne", "LEAD", "Studio Internal", hash_password("LeadPass123!"), now),
            (client_id, "client@apexpower.com", "Sarah Jenkins", "CLIENT", "Apexa Power", hash_password("ClientPass123!"), now),
        ]
        conn.executemany(
            "INSERT INTO users (id, email, full_name, role, organization, password_hash, created_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
            users,
        )

        retainer_id = "ret_apex_2026"
        conn.execute(
            """
            INSERT INTO retainers (id, client_org, title, monthly_credits, hourly_rate_usd, sla_response_hours, status, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (retainer_id, "Apexa Power", "Q4 2026 Digital Platform & Portal Retainer", 120.0, 150.0, 12, "ACTIVE", now),
        )

        append_ledger_entry(
            conn,
            retainer_id=retainer_id,
            deliverable_id=None,
            entry_type="ALLOCATION",
            credits_delta=120.0,
            note="Initial monthly retainer credit allocation for Q4 2026",
            actor_id=admin_id,
        )

        conn.execute(
            "INSERT OR IGNORE INTO credit_periods "
            "(id,retainer_id,period_start,period_end,allocated_credits,rollover_credits,status) "
            "VALUES (?, ?, ?, ?, ?, 0, 'OPEN')",
            (
                "prd_seed_2026",
                retainer_id,
                "2026-11-01T00:00:00+00:00",
                "2026-11-30T23:59:59+00:00",
                120.0,
            ),
        )

        deliverables = [
            (
                "del_01",
                retainer_id,
                "Design System & Monochrome Token Refresh",
                "Implement strict monochrome palette (#050505, white, greys) and Inter typography system across all primary landing views.",
                "HIGH",
                "APPROVED",
                25.0,
                25.0,
                0,
                "2026-11-30T18:00:00Z",
                lead_id,
                now,
            ),
            (
                "del_02",
                retainer_id,
                "Real-time Client Request Portal & Intake Form",
                "Develop secure portal interface for clients to submit change requests, track status transitions, and review audit logs.",
                "CRITICAL",
                "IN_REVIEW",
                40.0,
                0.0,
                0,
                "2026-12-05T18:00:00Z",
                lead_id,
                now,
            ),
            (
                "del_03",
                retainer_id,
                "Automated SLA Response & Escalation Webhook",
                "Configure background notification triggers when deliverable reviews approach SLA breach thresholds.",
                "MEDIUM",
                "IN_PROGRESS",
                20.0,
                0.0,
                0,
                "2026-12-10T18:00:00Z",
                lead_id,
                now,
            ),
        ]
        conn.executemany(
            """
            INSERT INTO deliverables
            (id, retainer_id, title, description, priority, status, estimated_credits, actual_credits, is_out_of_scope, sla_due_at, created_by, updated_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            deliverables,
        )

        append_ledger_entry(
            conn,
            retainer_id=retainer_id,
            deliverable_id="del_01",
            entry_type="DEBIT",
            credits_delta=-25.0,
            note="Client sign-off debit for 'Design System & Monochrome Token Refresh'",
            actor_id=client_id,
        )