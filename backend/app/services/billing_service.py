"""Retainers, billing periods, renewals, credit guardrails and burn forecasting."""
import calendar
import sqlite3
import uuid
from datetime import datetime, timedelta, timezone
from typing import Optional

from app.core.context import AppContext
from app.core.errors import ConflictError
from app.services.ledger_service import append_ledger_entry, credit_balance, utc_now
from app.services.notification_service import client_ids, notify, staff_ids

SYSTEM_USER_ID = "usr_system"
LOW_CREDIT_RATIO = 0.20
ACTIVE_WORK_STATES = ("IN_PROGRESS", "IN_REVIEW", "REVISION_REQUESTED")


def ensure_system_user(conn: sqlite3.Connection) -> None:
    """Non-login actor for automated ledger events (renewals, SLA breaches)."""
    conn.execute(
        """INSERT OR IGNORE INTO users (id, email, full_name, role, org_id, password_hash, is_active, created_at)
           VALUES (?, 'system@scopeledger.local', 'ScopeLedger System', 'ADMIN', NULL, '!', 0, ?)""",
        (SYSTEM_USER_ID, utc_now()),
    )


def add_months(dt: datetime, months: int) -> datetime:
    month_index = dt.month - 1 + months
    year, month = dt.year + month_index // 12, month_index % 12 + 1
    day = min(dt.day, calendar.monthrange(year, month)[1])
    return dt.replace(year=year, month=month, day=day)


def parse_dt(value: str) -> datetime:
    dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def credits_to_usd(retainer, credits: float) -> float:
    """1 credit = 1/credits_per_hour hours, billed at the retainer's hourly rate."""
    return round(float(credits) / float(retainer["credits_per_hour"]) * float(retainer["hourly_rate_usd"]), 2)


def create_retainer(ctx: AppContext, conn: sqlite3.Connection, *, org_id: str, title: str,
                    monthly_credits: float, hourly_rate_usd: float, actor_id: str,
                    credits_per_hour: float = 1.0, sla_response_hours: int = 24,
                    overage_policy: str = "HARD_CAP", rollover_policy: str = "NONE",
                    rollover_cap: float = 0.0, start: Optional[datetime] = None) -> str:
    retainer_id = f"ret_{uuid.uuid4().hex[:10]}"
    start = start or datetime.now(timezone.utc)
    conn.execute(
        """INSERT INTO retainers (id, org_id, title, monthly_credits, hourly_rate_usd, credits_per_hour,
           sla_response_hours, overage_policy, rollover_policy, rollover_cap, status, created_at)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'ACTIVE', ?)""",
        (retainer_id, org_id, title, monthly_credits, hourly_rate_usd, credits_per_hour, sla_response_hours,
         overage_policy, rollover_policy, rollover_cap, start.isoformat()),
    )
    conn.execute(
        "INSERT INTO retainer_periods (id, retainer_id, seq, period_start, period_end) VALUES (?, ?, 1, ?, ?)",
        (f"per_{uuid.uuid4().hex[:10]}", retainer_id, start.isoformat(), add_months(start, 1).isoformat()),
    )
    retainer = conn.execute("SELECT * FROM retainers WHERE id = ?", (retainer_id,)).fetchone()
    append_ledger_entry(
        ctx, conn, retainer_id=retainer_id, entry_type="ALLOCATION", credits_delta=monthly_credits,
        amount_usd=credits_to_usd(retainer, monthly_credits), actor_id=actor_id,
        note="Initial monthly retainer credit allocation", metadata={"period_seq": 1},
    )
    return retainer_id


def committed_credits(conn: sqlite3.Connection, retainer_id: str, exclude_deliverable: Optional[str] = None) -> float:
    marks = ",".join("?" for _ in ACTIVE_WORK_STATES)
    row = conn.execute(
        f"SELECT COALESCE(SUM(estimated_credits), 0) AS c FROM deliverables "
        f"WHERE retainer_id = ? AND status IN ({marks}) AND id != ?",
        (retainer_id, *ACTIVE_WORK_STATES, exclude_deliverable or ""),
    ).fetchone()
    return round(float(row["c"]), 4)


def assess_debit(retainer, balance: float, credits: float) -> dict:
    """Apply the retainer's overage policy to a prospective debit."""
    overage = round(max(0.0, credits - max(balance, 0.0)), 4)
    if overage > 0 and retainer["overage_policy"] == "HARD_CAP":
        raise ConflictError(
            "Insufficient credit balance for this sign-off. Ask the studio for a scope add-on or credit top-up.",
            {"balance": round(balance, 2), "required": round(credits, 2), "shortfall": round(overage, 2)},
        )
    return {
        "overage_credits": overage,
        "overage_usd": credits_to_usd(retainer, overage) if overage else 0.0,
        "policy": retainer["overage_policy"],
    }


def burn_forecast(conn: sqlite3.Connection, retainer, balance: float, now: Optional[datetime] = None) -> dict:
    now = now or datetime.now(timezone.utc)
    since = now - timedelta(days=30)
    spent = conn.execute(
        "SELECT COALESCE(-SUM(credits_delta), 0) AS s FROM ledger_entries "
        "WHERE retainer_id = ? AND entry_type = 'DEBIT' AND created_at >= ?",
        (retainer["id"], since.isoformat()),
    ).fetchone()["s"]
    age_days = max(1.0, (now - parse_dt(retainer["created_at"])).total_seconds() / 86400)
    window = min(30.0, age_days)
    burn = round(float(spent) / window, 4)
    runway = None
    depletion = None
    if burn > 0 and balance > 0:
        runway = round(balance / burn, 1)
        depletion = (now + timedelta(days=runway)).date().isoformat()
    return {"burn_rate_per_day": burn, "runway_days": runway, "projected_depletion_date": depletion, "window_days": round(window, 1)}


def current_period(conn: sqlite3.Connection, retainer_id: str):
    return conn.execute(
        "SELECT * FROM retainer_periods WHERE retainer_id = ? ORDER BY seq DESC LIMIT 1", (retainer_id,)
    ).fetchone()


def retainer_summary(conn: sqlite3.Connection, retainer) -> dict:
    d = dict(retainer)
    balance = credit_balance(conn, d["id"])
    committed = committed_credits(conn, d["id"])
    period = current_period(conn, d["id"])
    overage_usd = 0.0
    period_debited = period_capacity = 0.0
    if period:
        agg = conn.execute(
            "SELECT COALESCE(SUM(CASE WHEN entry_type = 'DEBIT' THEN -credits_delta END), 0) AS debited, "
            "COALESCE(SUM(CASE WHEN credits_delta > 0 THEN credits_delta END), 0) AS added "
            "FROM ledger_entries WHERE retainer_id = ? AND created_at >= ?", (d["id"], period["period_start"]),
        ).fetchone()
        period_debited, period_capacity = float(agg["debited"]), float(agg["added"])
        overage_usd = conn.execute(
            "SELECT COALESCE(SUM(amount_usd), 0) AS s FROM ledger_entries "
            "WHERE retainer_id = ? AND entry_type = 'OVERAGE' AND created_at >= ?",
            (d["id"], period["period_start"]),
        ).fetchone()["s"]
    d.update({
        "credit_balance": round(balance, 2),
        "committed_credits": round(committed, 2),
        "available_credits": round(balance - committed, 2),
        "period": dict(period) if period else None,
        "overage_usd_this_period": round(float(overage_usd), 2),
        "period_debited": round(period_debited, 2),
        "period_capacity": round(period_capacity, 2),
        "balance_usd_value": credits_to_usd(retainer, max(balance, 0)),
        "pending_scope_requests": conn.execute(
            "SELECT COUNT(*) FROM scope_requests WHERE retainer_id = ? AND status IN ('PENDING','REQUESTED')", (d["id"],)
        ).fetchone()[0],
        **burn_forecast(conn, retainer, balance),
    })
    return d


def check_low_credit(ctx: AppContext, conn: sqlite3.Connection, retainer_id: str) -> None:
    r = conn.execute("SELECT * FROM retainers WHERE id = ?", (retainer_id,)).fetchone()
    balance = credit_balance(conn, retainer_id)
    low = balance <= r["monthly_credits"] * LOW_CREDIT_RATIO
    if low and not r["low_credit_alerted"]:
        conn.execute("UPDATE retainers SET low_credit_alerted = 1 WHERE id = ?", (retainer_id,))
        recipients = staff_ids(conn) + client_ids(conn, r["org_id"])
        notify(conn, recipients, "LOW_CREDITS", "Retainer credits running low",
               f"'{r['title']}' has {balance:.1f} credits left ({LOW_CREDIT_RATIO:.0%} of the monthly allocation or less).",
               link=f"retainer:{retainer_id}", email=True)
    elif not low and r["low_credit_alerted"]:
        conn.execute("UPDATE retainers SET low_credit_alerted = 0 WHERE id = ?", (retainer_id,))


def run_renewals(ctx: AppContext, now: Optional[datetime] = None) -> int:
    """Close elapsed billing periods and open the next one (idempotent)."""
    now = now or datetime.now(timezone.utc)
    renewed = 0
    with ctx.db.connect() as conn:
        ids = [r["id"] for r in conn.execute("SELECT id FROM retainers WHERE status = 'ACTIVE'").fetchall()]
    for retainer_id in ids:
        while True:
            with ctx.db.transaction() as conn:
                retainer = conn.execute("SELECT * FROM retainers WHERE id = ?", (retainer_id,)).fetchone()
                period = current_period(conn, retainer_id)
                if not retainer or retainer["status"] != "ACTIVE" or not period or parse_dt(period["period_end"]) > now:
                    break
                balance = credit_balance(conn, retainer_id)
                carry = 0.0
                if balance > 0:
                    keep = min(balance, retainer["rollover_cap"]) if retainer["rollover_policy"] == "ROLLOVER" else 0.0
                    expire = round(balance - keep, 4)
                    carry = keep
                    if expire > 0:
                        append_ledger_entry(
                            ctx, conn, retainer_id=retainer_id, entry_type="EXPIRY", credits_delta=-expire,
                            amount_usd=credits_to_usd(retainer, expire), actor_id=SYSTEM_USER_ID,
                            note=f"Unused credits expired at end of period {period['seq']}",
                            metadata={"period_seq": period["seq"]},
                        )
                if carry > 0:
                    append_ledger_entry(
                        ctx, conn, retainer_id=retainer_id, entry_type="ROLLOVER", credits_delta=0,
                        actor_id=SYSTEM_USER_ID, note=f"{carry:.2f} credits rolled over into period {period['seq'] + 1}",
                        metadata={"period_seq": period["seq"] + 1, "rolled_credits": carry},
                    )
                conn.execute("UPDATE retainer_periods SET closed_at = ? WHERE id = ?", (now.isoformat(), period["id"]))
                new_start = parse_dt(period["period_end"])
                conn.execute(
                    "INSERT INTO retainer_periods (id, retainer_id, seq, period_start, period_end) VALUES (?, ?, ?, ?, ?)",
                    (f"per_{uuid.uuid4().hex[:10]}", retainer_id, period["seq"] + 1, new_start.isoformat(),
                     add_months(new_start, 1).isoformat()),
                )
                append_ledger_entry(
                    ctx, conn, retainer_id=retainer_id, entry_type="ALLOCATION",
                    credits_delta=retainer["monthly_credits"],
                    amount_usd=credits_to_usd(retainer, retainer["monthly_credits"]), actor_id=SYSTEM_USER_ID,
                    note=f"Monthly allocation for period {period['seq'] + 1}",
                    metadata={"period_seq": period["seq"] + 1},
                )
                conn.execute("UPDATE retainers SET low_credit_alerted = 0 WHERE id = ?", (retainer_id,))
                notify(conn, staff_ids(conn) + client_ids(conn, retainer["org_id"]), "RENEWAL",
                       "Retainer renewed",
                       f"'{retainer['title']}' started billing period {period['seq'] + 1} with "
                       f"{retainer['monthly_credits']:.1f} new credits.", link=f"retainer:{retainer_id}")
                renewed += 1
    return renewed
