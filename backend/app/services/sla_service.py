"""SLA clocks.

Two clocks per deliverable:
* **response** - first studio action (starting work or a staff comment) must happen
  within the retainer's ``sla_response_hours`` of creation.
* **delivery** - work must be submitted for review by ``sla_due_at``. The clock stops
  on submission, so client review time never counts against the studio.
"""
from datetime import datetime, timedelta, timezone
from typing import Optional

from app.core.context import AppContext
from app.services.billing_service import SYSTEM_USER_ID, parse_dt
from app.services.ledger_service import append_ledger_entry
from app.services.notification_service import client_ids, notify, staff_ids

AT_RISK_FRACTION = 0.25
AT_RISK_MIN = timedelta(hours=4)
_SEVERITY = {"BREACHED": 3, "AT_RISK": 2, "ON_TRACK": 1, "MET": 0, "MET_LATE": 0, "NA": 0}


def _clock(start: datetime, due: datetime, done_at: Optional[datetime], now: datetime) -> dict:
    out = {"due_at": due.isoformat()}
    if done_at is not None:
        out["state"] = "MET" if done_at <= due else "MET_LATE"
        out["completed_at"] = done_at.isoformat()
        return out
    remaining = due - now
    total = max(due - start, timedelta(seconds=1))
    if remaining <= timedelta(0):
        out["state"] = "BREACHED"
    elif remaining <= max(total * AT_RISK_FRACTION, AT_RISK_MIN):
        out["state"] = "AT_RISK"
    else:
        out["state"] = "ON_TRACK"
    out["seconds_remaining"] = int(remaining.total_seconds())
    return out


def sla_view(d, now: Optional[datetime] = None) -> dict:
    now = now or datetime.now(timezone.utc)
    start = parse_dt(d["created_at"])
    response = _clock(start, parse_dt(d["response_due_at"]),
                      parse_dt(d["first_response_at"]) if d["first_response_at"] else None, now)
    delivery = _clock(start, parse_dt(d["sla_due_at"]),
                      parse_dt(d["submitted_at"]) if d["submitted_at"] else None, now)
    worst = max(response["state"], delivery["state"], key=lambda s: _SEVERITY[s])
    return {"response": response, "delivery": delivery, "state": worst}


def scan_sla(ctx: AppContext, now: Optional[datetime] = None) -> int:
    """Record breaches on the ledger (once each) and alert on newly at-risk work."""
    now = now or datetime.now(timezone.utc)
    events = 0
    with ctx.db.connect() as conn:
        rows = conn.execute(
            """SELECT d.id FROM deliverables d JOIN retainers r ON r.id = d.retainer_id
               WHERE d.status != 'APPROVED' AND r.status = 'ACTIVE'
                 AND (d.response_breach_logged = 0 OR d.delivery_breach_logged = 0 OR d.at_risk_notified = 0)"""
        ).fetchall()
    for row in rows:
        with ctx.db.transaction() as conn:
            d = conn.execute("SELECT * FROM deliverables WHERE id = ?", (row["id"],)).fetchone()
            r = conn.execute("SELECT * FROM retainers WHERE id = ?", (d["retainer_id"],)).fetchone()
            view = sla_view(d, now)
            recipients = staff_ids(conn) + client_ids(conn, r["org_id"])
            for clock, flag in (("response", "response_breach_logged"), ("delivery", "delivery_breach_logged")):
                if view[clock]["state"] == "BREACHED" and not d[flag]:
                    conn.execute(f"UPDATE deliverables SET {flag} = 1 WHERE id = ?", (d["id"],))
                    append_ledger_entry(
                        ctx, conn, retainer_id=d["retainer_id"], deliverable_id=d["id"], entry_type="SLA_BREACH",
                        credits_delta=0, actor_id=SYSTEM_USER_ID,
                        note=f"SLA {clock} breach on '{d['title']}'",
                        metadata={"clock": clock, "due_at": view[clock]["due_at"]},
                    )
                    notify(conn, recipients, "SLA_BREACH", f"SLA {clock} breached",
                           f"'{d['title']}' missed its {clock} SLA.", link=f"deliverable:{d['id']}", email=True)
                    events += 1
            if view["state"] == "AT_RISK" and not d["at_risk_notified"]:
                conn.execute("UPDATE deliverables SET at_risk_notified = 1 WHERE id = ?", (d["id"],))
                notify(conn, staff_ids(conn), "SLA_AT_RISK", "Deliverable at risk of SLA breach",
                       f"'{d['title']}' is approaching an SLA deadline.", link=f"deliverable:{d['id']}")
                events += 1
    return events
