import csv
import io
import json

from app.core import validation as v
from app.core.errors import ConflictError, ValidationError
from app.routes.router import Response, Request, route
from app.services.access import load_retainer, is_staff
from app.services.billing_service import (
    check_low_credit, create_retainer, credits_to_usd, retainer_summary,
)
from app.services.ledger_service import (
    HASH_SPEC, append_ledger_entry, create_checkpoint, credit_balance, serialize_entry, utc_now, verify_ledger_chain,
)
from app.services.notification_service import audit
from app.services.workflow_service import create_deliverable, create_scope_request, serialize_deliverable, serialize_scope_request

PRIORITIES = ("LOW", "MEDIUM", "HIGH", "CRITICAL")
DELIVERABLE_STATES = ("BACKLOG", "IN_PROGRESS", "IN_REVIEW", "REVISION_REQUESTED", "APPROVED")
OVERAGE_POLICIES = ("HARD_CAP", "WARN", "BILL")
ROLLOVER_POLICIES = ("NONE", "ROLLOVER")


def retainer_config(body: dict, *, partial: bool) -> dict:
    """Validated retainer settings. With partial=True only supplied keys are returned."""
    out = {}
    specs = {
        "title": lambda: v.text(body, "title", max_len=200),
        "monthly_credits": lambda: v.number(body, "monthly_credits", minimum=0, exclusive_min=True, maximum=100000),
        "hourly_rate_usd": lambda: v.number(body, "hourly_rate_usd", minimum=0, exclusive_min=True, maximum=100000),
        "credits_per_hour": lambda: v.number(body, "credits_per_hour", minimum=0, exclusive_min=True, maximum=1000),
        "sla_response_hours": lambda: v.integer(body, "sla_response_hours", minimum=1, maximum=24 * 30),
        "overage_policy": lambda: v.choice(body, "overage_policy", OVERAGE_POLICIES),
        "rollover_policy": lambda: v.choice(body, "rollover_policy", ROLLOVER_POLICIES),
        "rollover_cap": lambda: v.number(body, "rollover_cap", minimum=0, maximum=100000),
    }
    defaults = {"monthly_credits": 100.0, "hourly_rate_usd": 150.0, "credits_per_hour": 1.0, "sla_response_hours": 24,
                "overage_policy": "HARD_CAP", "rollover_policy": "NONE", "rollover_cap": 0.0}
    for key, fn in specs.items():
        if key in body:
            out[key] = fn()
        elif not partial:
            if key == "title":
                out[key] = fn()  # raises "required"
            else:
                out[key] = defaults[key]
    if partial and "status" in body:
        out["status"] = v.choice(body, "status", ("ACTIVE", "PAUSED", "ARCHIVED"))
    return out


@route("GET", "/api/retainers", tag="Retainers", summary="List visible retainers with balances and forecasts")
def list_retainers(req: Request):
    with req.ctx.db.connect() as conn:
        sql = "SELECT r.*, o.name AS org_name FROM retainers r JOIN organizations o ON o.id = r.org_id"
        params: tuple = ()
        if req.user["role"] == "CLIENT":
            sql += " WHERE r.org_id = ?"
            params = (req.user["org_id"],)
        rows = conn.execute(sql + " ORDER BY o.name, r.created_at", params).fetchall()
        return {"retainers": [retainer_summary(conn, r) for r in rows]}


@route("GET", "/api/retainers/{retainer_id}", tag="Retainers", summary="One retainer with balance, period and burn forecast")
def get_retainer(req: Request):
    with req.ctx.db.connect() as conn:
        return {"retainer": retainer_summary(conn, load_retainer(conn, req.user, req.params["retainer_id"]))}


@route("PATCH", "/api/retainers/{retainer_id}", roles=("ADMIN",), tag="Retainers", summary="Update retainer terms or status (admin)")
def patch_retainer(req: Request):
    changes = retainer_config(req.json(), partial=True)
    if not changes:
        raise ValidationError("No changes supplied.")
    with req.ctx.db.transaction() as conn:
        r = load_retainer(conn, req.user, req.params["retainer_id"])
        diff = {k: val for k, val in changes.items() if r[k] != val}
        if diff:
            conn.execute(f"UPDATE retainers SET {', '.join(f'{k} = ?' for k in diff)} WHERE id = ?", (*diff.values(), r["id"]))
            audit(conn, req.user["id"], "retainer.updated", r["id"], req.ip, {k: [r[k], val] for k, val in diff.items()})
        return {"retainer": retainer_summary(conn, load_retainer(conn, req.user, r["id"]))}


@route("POST", "/api/retainers/{retainer_id}/credits", roles=("ADMIN",), status=201, tag="Retainers",
       summary="Post a credit adjustment or refund to the ledger (admin)")
def post_credits(req: Request):
    body = req.json()
    entry_type = v.choice(body, "entry_type", ("ADJUSTMENT", "REFUND"))
    credits = v.number(body, "credits", minimum=-100000, maximum=100000)
    note = v.text(body, "note", max_len=300)
    if credits == 0:
        raise ValidationError("'credits' must not be zero.", {"field": "credits"})
    if entry_type == "REFUND" and credits < 0:
        raise ValidationError("A refund must be a positive number of credits.", {"field": "credits"})
    with req.ctx.db.transaction() as conn:
        r = load_retainer(conn, req.user, req.params["retainer_id"])
        entry = append_ledger_entry(
            req.ctx, conn, retainer_id=r["id"], entry_type=entry_type, credits_delta=credits,
            amount_usd=credits_to_usd(r, abs(credits)), actor_id=req.user["id"], note=note,
            metadata={"manual": True},
        )
        audit(conn, req.user["id"], f"ledger.{entry_type.lower()}", r["id"], req.ip, {"credits": credits})
        check_low_credit(req.ctx, conn, r["id"])
        return {"entry": entry, "credit_balance": round(credit_balance(conn, r["id"]), 2)}


@route("GET", "/api/retainers/{retainer_id}/deliverables", tag="Deliverables", summary="List deliverables (paginated)")
def list_deliverables(req: Request):
    limit = v.query_int(req.query, "limit", 100, 1, 500)
    offset = v.query_int(req.query, "offset", 0, 0, 10**7)
    status = req.query.get("status", [None])[0]
    if status and status not in DELIVERABLE_STATES:
        raise ValidationError("Unknown status filter.", {"field": "status"})
    with req.ctx.db.connect() as conn:
        r = load_retainer(conn, req.user, req.params["retainer_id"])
        where, args = "retainer_id = ?", [r["id"]]
        if status:
            where, args = where + " AND status = ?", args + [status]
        total = conn.execute(f"SELECT COUNT(*) FROM deliverables WHERE {where}", args).fetchone()[0]
        rows = conn.execute(f"SELECT * FROM deliverables WHERE {where} ORDER BY updated_at DESC LIMIT ? OFFSET ?",
                            args + [limit, offset]).fetchall()
        return {"deliverables": [serialize_deliverable(d) for d in rows], "total": total, "limit": limit, "offset": offset}


@route("POST", "/api/retainers/{retainer_id}/deliverables", status=201, tag="Deliverables",
       summary="Create an in-scope deliverable (staff)")
def post_deliverable(req: Request):
    body = req.json()
    if body.get("is_out_of_scope"):
        raise ValidationError("Out-of-scope work must be proposed as a scope request so the client can approve it first.",
                              {"field": "is_out_of_scope"})
    deliverable = create_deliverable(
        req.ctx, req.user, req.params["retainer_id"],
        title=v.text(body, "title", max_len=200), description=v.text(body, "description", max_len=4000),
        priority=v.choice(body, "priority", PRIORITIES, default="MEDIUM"),
        estimated_credits=v.number(body, "estimated_credits", default=10.0, minimum=0, maximum=100000),
        sla_due_at=v.iso_datetime(body, "sla_due_at"),
    )
    return {"deliverable": deliverable}


@route("GET", "/api/retainers/{retainer_id}/scope-requests", tag="Scope changes", summary="List scope-change requests")
def list_scope_requests(req: Request):
    with req.ctx.db.connect() as conn:
        r = load_retainer(conn, req.user, req.params["retainer_id"])
        rows = conn.execute(
            """SELECT s.*, ru.full_name AS requested_by_name, qu.full_name AS quoted_by_name, du.full_name AS decided_by_name
               FROM scope_requests s JOIN users ru ON ru.id = s.requested_by
               LEFT JOIN users qu ON qu.id = s.quoted_by LEFT JOIN users du ON du.id = s.decided_by
               WHERE s.retainer_id = ? ORDER BY s.created_at DESC""", (r["id"],)).fetchall()
        out = []
        for row in rows:
            d = serialize_scope_request(row)
            d["requested_by_name"], d["quoted_by_name"], d["decided_by_name"] = (
                row["requested_by_name"], row["quoted_by_name"], row["decided_by_name"])
            if row["estimated_credits"]:
                d["billable_usd"] = credits_to_usd(r, row["estimated_credits"])
            out.append(d)
        return {"scope_requests": out}


@route("POST", "/api/retainers/{retainer_id}/scope-requests", status=201, tag="Scope changes",
       summary="Submit (client) or quote (staff) a scope-change request")
def post_scope_request(req: Request):
    body = req.json()
    staff = is_staff(req.user)
    created = create_scope_request(
        req.ctx, req.user, req.params["retainer_id"],
        title=v.text(body, "title", max_len=200), description=v.text(body, "description", max_len=4000),
        priority=v.choice(body, "priority", PRIORITIES, default="MEDIUM"),
        estimated_credits=v.number(body, "estimated_credits", required=staff, minimum=0, exclusive_min=True, maximum=100000)
        if staff else None,
        sla_due_at=v.iso_datetime(body, "sla_due_at") if staff else None,
    )
    return {"scope_request": created}


# ------------------------------- Ledger ------------------------------------ #
@route("GET", "/api/retainers/{retainer_id}/ledger", tag="Ledger", summary="Ledger entries, chain verification and checkpoints")
def get_ledger(req: Request):
    limit = v.query_int(req.query, "limit", 200, 1, 1000)
    offset = v.query_int(req.query, "offset", 0, 0, 10**7)
    order = "DESC" if req.query.get("order", ["asc"])[0].lower() == "desc" else "ASC"
    with req.ctx.db.connect() as conn:
        r = load_retainer(conn, req.user, req.params["retainer_id"])
        total = conn.execute("SELECT COUNT(*) FROM ledger_entries WHERE retainer_id = ?", (r["id"],)).fetchone()[0]
        rows = conn.execute(
            f"""SELECT l.*, u.full_name AS actor_name FROM ledger_entries l JOIN users u ON u.id = l.actor_id
                WHERE l.retainer_id = ? ORDER BY l.seq {order} LIMIT ? OFFSET ?""", (r["id"], limit, offset)).fetchall()
        entries = []
        for row in rows:
            e = serialize_entry(row)
            e["actor_name"] = row["actor_name"]
            entries.append(e)
        checkpoints = [dict(c) for c in conn.execute(
            "SELECT id, head_seq, head_hash, created_at FROM ledger_checkpoints WHERE retainer_id = ? "
            "ORDER BY head_seq DESC LIMIT 10", (r["id"],)).fetchall()]
        return {
            "retainer_id": r["id"],
            "credit_balance": round(credit_balance(conn, r["id"]), 2),
            "verification": verify_ledger_chain(req.ctx, conn, r["id"]),
            "ledger_entries": entries, "total": total, "limit": limit, "offset": offset, "order": order.lower(),
            "checkpoints": checkpoints, "hash_spec": HASH_SPEC,
        }


@route("GET", "/api/retainers/{retainer_id}/ledger/verify", tag="Ledger", summary="Re-verify the full hash chain server-side")
def verify_ledger(req: Request):
    with req.ctx.db.connect() as conn:
        r = load_retainer(conn, req.user, req.params["retainer_id"])
        return {"retainer_id": r["id"], "verification": verify_ledger_chain(req.ctx, conn, r["id"])}


def _csv_safe(value) -> str:
    s = "" if value is None else str(value)
    return "'" + s if s[:1] in ("=", "+", "-", "@", "\t", "\r") else s


@route("GET", "/api/retainers/{retainer_id}/ledger/export", tag="Ledger",
       summary="Download the full ledger as JSON (verifiable offline) or CSV")
def export_ledger(req: Request):
    fmt = req.query.get("format", ["json"])[0].lower()
    if fmt not in ("json", "csv"):
        raise ValidationError("format must be 'json' or 'csv'.", {"field": "format"})
    with req.ctx.db.connect() as conn:
        r = load_retainer(conn, req.user, req.params["retainer_id"])
        rows = conn.execute("SELECT * FROM ledger_entries WHERE retainer_id = ? ORDER BY seq", (r["id"],)).fetchall()
        entries = [{k: row[k] for k in row.keys() if k != "entry_mac"} for row in rows]
        verification = verify_ledger_chain(req.ctx, conn, r["id"])
        checkpoints = [dict(c) for c in conn.execute(
            "SELECT id, head_seq, head_hash, created_at FROM ledger_checkpoints WHERE retainer_id = ? ORDER BY head_seq",
            (r["id"],)).fetchall()]
        safe_name = f"ledger-{r['id']}"
        if fmt == "json":
            payload = {"exported_at": utc_now(), "retainer": {"id": r["id"], "title": r["title"], "organization": r["org_name"]},
                       "hash_spec": HASH_SPEC, "server_verification": verification, "checkpoints": checkpoints, "entries": entries}
            return Response(200, raw=json.dumps(payload, indent=2).encode(), content_type="application/json; charset=utf-8",
                            headers=[("Content-Disposition", f'attachment; filename="{safe_name}.json"')])
        buf = io.StringIO()
        cols = ["seq", "created_at", "entry_type", "credits_delta", "amount_usd", "note", "deliverable_id", "actor_id",
                "prev_hash", "entry_hash", "id", "metadata"]
        w = csv.writer(buf)
        w.writerow(cols)
        for e in entries:
            w.writerow([_csv_safe(e[c]) for c in cols])
        return Response(200, raw=buf.getvalue().encode(), content_type="text/csv; charset=utf-8",
                        headers=[("Content-Disposition", f'attachment; filename="{safe_name}.csv"')])


@route("POST", "/api/retainers/{retainer_id}/checkpoints", roles=("ADMIN", "LEAD"), status=201, tag="Ledger",
       summary="Record a head-hash checkpoint now")
def post_checkpoint(req: Request):
    with req.ctx.db.transaction() as conn:
        r = load_retainer(conn, req.user, req.params["retainer_id"])
        cp = create_checkpoint(req.ctx, conn, r["id"])
        if not cp:
            raise ConflictError("The ledger has not changed since the last checkpoint.")
        audit(conn, req.user["id"], "ledger.checkpoint", r["id"], req.ip, {"head_seq": cp["head_seq"]})
        return {"checkpoint": {k: cp[k] for k in ("id", "head_seq", "head_hash", "created_at")}}


@route("GET", "/api/retainers/{retainer_id}/billing", tag="Billing", summary="Per-period billing statement")
def billing_statement(req: Request):
    with req.ctx.db.connect() as conn:
        r = load_retainer(conn, req.user, req.params["retainer_id"])
        periods = conn.execute("SELECT * FROM retainer_periods WHERE retainer_id = ? ORDER BY seq", (r["id"],)).fetchall()
        entries = conn.execute(
            "SELECT entry_type, credits_delta, amount_usd, created_at FROM ledger_entries WHERE retainer_id = ?", (r["id"],)
        ).fetchall()
        out = []
        for p in periods:
            bucket = {"allocated": 0.0, "debited": 0.0, "expired": 0.0, "addon_credits": 0.0, "addon_usd": 0.0,
                      "overage_usd": 0.0, "adjustments": 0.0}
            for e in entries:
                if not (p["period_start"] <= e["created_at"] < p["period_end"]):
                    continue
                t, d = e["entry_type"], e["credits_delta"]
                if t == "ALLOCATION":
                    bucket["allocated"] += d
                elif t == "DEBIT":
                    bucket["debited"] += -d
                elif t == "EXPIRY":
                    bucket["expired"] += -d
                elif t == "SCOPE_CHANGE_ADDON":
                    bucket["addon_credits"] += d
                    bucket["addon_usd"] += e["amount_usd"]
                elif t == "OVERAGE":
                    bucket["overage_usd"] += e["amount_usd"]
                elif t in ("ADJUSTMENT", "REFUND"):
                    bucket["adjustments"] += d
            out.append({"seq": p["seq"], "period_start": p["period_start"], "period_end": p["period_end"],
                        "closed": bool(p["closed_at"]), **{k: round(val, 2) for k, val in bucket.items()},
                        "billable_usd": round(bucket["addon_usd"] + bucket["overage_usd"], 2)})
        return {"retainer_id": r["id"], "periods": out}


@route("POST", "/api/admin/retainers", roles=("ADMIN",), status=201, tag="Admin",
       summary="Create an additional retainer for an existing organization")
def admin_create_retainer(req: Request):
    body = req.json()
    cfg = retainer_config(body, partial=False)
    org_id = v.text(body, "org_id", max_len=64)
    with req.ctx.db.transaction() as conn:
        if not conn.execute("SELECT 1 FROM organizations WHERE id = ?", (org_id,)).fetchone():
            raise ValidationError("Unknown organization.", {"field": "org_id"})
        rid = create_retainer(req.ctx, conn, org_id=org_id, actor_id=req.user["id"], **cfg)
        audit(conn, req.user["id"], "retainer.created", rid, req.ip)
        return {"retainer_id": rid}
