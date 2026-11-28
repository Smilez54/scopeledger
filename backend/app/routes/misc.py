from app.core import validation as v
from app.routes.router import ROUTES, Response, Request, route
from app.services.access import is_staff
from app.services.billing_service import retainer_summary
from app.services.ledger_service import utc_now
from app.services.workflow_service import serialize_deliverable


@route("GET", "/api/dashboard", tag="Overview", summary="Cross-retainer overview: balances, runway, SLA risk, pending decisions")
def dashboard(req: Request):
    with req.ctx.db.connect() as conn:
        sql = "SELECT r.*, o.name AS org_name FROM retainers r JOIN organizations o ON o.id = r.org_id WHERE r.status != 'ARCHIVED'"
        params: tuple = ()
        if req.user["role"] == "CLIENT":
            sql += " AND r.org_id = ?"
            params = (req.user["org_id"],)
        retainers = conn.execute(sql + " ORDER BY o.name", params).fetchall()
        summaries, attention, pending = [], [], []
        counts = {"BREACHED": 0, "AT_RISK": 0, "ON_TRACK": 0}
        for r in retainers:
            s = retainer_summary(conn, r)
            summaries.append(s)
            for d in conn.execute("SELECT * FROM deliverables WHERE retainer_id = ? AND status != 'APPROVED'", (r["id"],)):
                ser = serialize_deliverable(d)
                state = ser["sla"]["state"]
                if state in counts:
                    counts[state] += 1
                if state in ("BREACHED", "AT_RISK"):
                    attention.append({"id": d["id"], "title": d["title"], "retainer_id": r["id"], "org_name": r["org_name"],
                                      "status": d["status"], "sla": ser["sla"]})
            for sr in conn.execute(
                "SELECT id, title, status, estimated_credits, created_at FROM scope_requests "
                "WHERE retainer_id = ? AND status IN ('REQUESTED','PENDING') ORDER BY created_at", (r["id"],)):
                pending.append({**dict(sr), "retainer_id": r["id"], "org_name": r["org_name"]})
            review = conn.execute("SELECT COUNT(*) FROM deliverables WHERE retainer_id = ? AND status = 'IN_REVIEW'", (r["id"],)).fetchone()[0]
            s["awaiting_review"] = review
        attention.sort(key=lambda a: (a["sla"]["state"] != "BREACHED", a["sla"]["delivery"]["due_at"]))
        return {
            "retainers": summaries, "attention": attention[:10], "pending_scope_requests": pending,
            "sla_counts": counts,
            "totals": {"credit_balance": round(sum(s["credit_balance"] for s in summaries), 2),
                       "overage_usd": round(sum(s["overage_usd_this_period"] for s in summaries), 2),
                       "awaiting_review": sum(s["awaiting_review"] for s in summaries)},
            "generated_at": utc_now(),
        }


@route("GET", "/api/notifications", tag="Notifications", summary="Your notifications, newest first")
def list_notifications(req: Request):
    limit = v.query_int(req.query, "limit", 30, 1, 200)
    offset = v.query_int(req.query, "offset", 0, 0, 10**7)
    unread_only = req.query.get("unread", ["0"])[0] in ("1", "true")
    with req.ctx.db.connect() as conn:
        where = "user_id = ?" + (" AND read_at IS NULL" if unread_only else "")
        rows = conn.execute(f"SELECT * FROM notifications WHERE {where} ORDER BY created_at DESC, rowid DESC LIMIT ? OFFSET ?",
                            (req.user["id"], limit, offset)).fetchall()
        unread = conn.execute("SELECT COUNT(*) FROM notifications WHERE user_id = ? AND read_at IS NULL", (req.user["id"],)).fetchone()[0]
        return {"notifications": [dict(r) for r in rows], "unread": unread}


@route("POST", "/api/notifications/read", tag="Notifications", summary="Mark notifications read (ids or all)")
def mark_read(req: Request):
    body = req.json()
    with req.ctx.db.transaction() as conn:
        if body.get("all"):
            conn.execute("UPDATE notifications SET read_at = ? WHERE user_id = ? AND read_at IS NULL", (utc_now(), req.user["id"]))
        else:
            ids = body.get("ids")
            if not isinstance(ids, list) or not all(isinstance(i, str) for i in ids) or len(ids) > 200:
                from app.core.errors import ValidationError
                raise ValidationError("Provide 'all': true or a list of notification ids.")
            for i in ids:
                conn.execute("UPDATE notifications SET read_at = ? WHERE id = ? AND user_id = ? AND read_at IS NULL",
                             (utc_now(), i, req.user["id"]))
        unread = conn.execute("SELECT COUNT(*) FROM notifications WHERE user_id = ? AND read_at IS NULL", (req.user["id"],)).fetchone()[0]
    return {"unread": unread}


@route("GET", "/api/openapi.json", auth=False, tag="System", summary="OpenAPI 3 description of this API")
def openapi(req: Request):
    paths: dict = {}
    for r in ROUTES:
        op = {
            "summary": r.summary, "tags": [r.tag],
            "security": [{"cookieAuth": []}, {"bearerAuth": []}] if r.auth else [],
            "parameters": [{"name": p, "in": "path", "required": True, "schema": {"type": "string"}}
                           for p in __import__("re").findall(r"\{(\w+)\}", r.template)],
            "responses": {str(r.status): {"description": "Success"}, "4XX": {"description": "Client error: {error:{code,message,details}}"}},
        }
        if r.roles:
            op["description"] = "Allowed roles: " + ", ".join(r.roles)
        if r.method in ("POST", "PATCH", "PUT"):
            op["requestBody"] = {"content": {"application/json": {"schema": {"type": "object"}}}}
        paths.setdefault(r.template, {})[r.method.lower()] = op
    return {
        "openapi": "3.0.3",
        "info": {"title": "ScopeLedger API", "version": "2.0.0",
                 "description": "Retainer governance with a tamper-evident SHA-256 audit ledger."},
        "components": {"securitySchemes": {
            "cookieAuth": {"type": "apiKey", "in": "cookie", "name": "sl_session",
                           "description": "Unsafe methods also need header X-Requested-With: ScopeLedger"},
            "bearerAuth": {"type": "http", "scheme": "bearer", "bearerFormat": "JWT"}}},
        "paths": paths,
    }
