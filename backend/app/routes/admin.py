from app.core import validation as v
from app.core.errors import ValidationError
from app.routes.retainers import retainer_config
from app.routes.router import Response, Request, route
from app.services import account_service as accounts
from app.services.billing_service import create_retainer
from app.services.jobs import run_all
from app.services.notification_service import audit

ADMIN = ("ADMIN",)


@route("GET", "/api/admin/users", roles=ADMIN, tag="Admin", summary="List users and pending invitations")
def list_users(req: Request):
    return {"users": accounts.list_users(req.ctx)}


@route("PATCH", "/api/admin/users/{user_id}", roles=ADMIN, tag="Admin", summary="Activate/deactivate a user or change a staff role")
def patch_user(req: Request):
    body = req.json()
    is_active = body["is_active"] if "is_active" in body else None
    if is_active is not None and not isinstance(is_active, bool):
        raise ValidationError("'is_active' must be true or false.", {"field": "is_active"})
    role = v.choice(body, "role", ("ADMIN", "LEAD", "CLIENT"), default="") if body.get("role") else None
    if is_active is None and role is None:
        raise ValidationError("No changes supplied.")
    return {"user": accounts.update_user(req.ctx, req.user, req.params["user_id"], is_active=is_active, role=role, ip=req.ip)}


@route("POST", "/api/admin/users/invite", roles=ADMIN, status=201, tag="Admin", summary="Invite a teammate or client user")
def invite(req: Request):
    body = req.json()
    role = v.choice(body, "role", ("ADMIN", "LEAD", "CLIENT"))
    org_id = v.text(body, "org_id", required=role == "CLIENT", max_len=64) or None
    with req.ctx.db.transaction() as conn:
        if org_id and not conn.execute("SELECT 1 FROM organizations WHERE id = ?", (org_id,)).fetchone():
            raise ValidationError("Unknown organization.", {"field": "org_id"})
        url = accounts.create_invite(req.ctx, conn, inviter_id=req.user["id"], email=v.email(body),
                                     full_name=v.text(body, "full_name", max_len=120), role=role,
                                     org_id=org_id if role == "CLIENT" else None)
        audit(conn, req.user["id"], "admin.invite", body["email"].strip().lower(), req.ip, {"role": role})
    return {"message": "Invitation created.", "invite_url": url}


@route("GET", "/api/admin/organizations", roles=("ADMIN", "LEAD"), tag="Admin", summary="List client organizations")
def list_orgs(req: Request):
    with req.ctx.db.connect() as conn:
        rows = conn.execute(
            """SELECT o.id, o.name, o.created_at,
                      (SELECT COUNT(*) FROM users u WHERE u.org_id = o.id AND u.is_active = 1) AS users,
                      (SELECT COUNT(*) FROM retainers r WHERE r.org_id = o.id) AS retainers
               FROM organizations o ORDER BY o.name""").fetchall()
        return {"organizations": [dict(r) for r in rows]}


@route("POST", "/api/admin/onboard", roles=ADMIN, status=201, tag="Admin",
       summary="Onboard a client: organization + first retainer + invitation (no password is ever set by an admin)")
def onboard(req: Request):
    body = req.json()
    cfg = retainer_config({**body, "title": body.get("retainer_title", "")}, partial=False)
    org_name = v.text(body, "organization", max_len=120)
    email = v.email(body)
    full_name = v.text(body, "full_name", max_len=120)
    with req.ctx.db.transaction() as conn:
        org_id = accounts.ensure_organization(conn, org_name)
        rid = create_retainer(req.ctx, conn, org_id=org_id, actor_id=req.user["id"], **cfg)
        url = accounts.create_invite(req.ctx, conn, inviter_id=req.user["id"], email=email, full_name=full_name,
                                     role="CLIENT", org_id=org_id)
        audit(conn, req.user["id"], "admin.onboard", rid, req.ip, {"organization": org_name})
    return {"message": "Client onboarded. Share the invitation link securely.", "retainer_id": rid,
            "org_id": org_id, "invite_url": url}


@route("GET", "/api/admin/audit", roles=ADMIN, tag="Admin", summary="Append-only audit trail (paginated)")
def audit_log(req: Request):
    limit = v.query_int(req.query, "limit", 100, 1, 500)
    offset = v.query_int(req.query, "offset", 0, 0, 10**7)
    with req.ctx.db.connect() as conn:
        total = conn.execute("SELECT COUNT(*) FROM audit_events").fetchone()[0]
        rows = conn.execute(
            """SELECT a.id, a.action, a.target, a.ip, a.details, a.created_at, u.full_name AS actor_name, u.email AS actor_email
               FROM audit_events a LEFT JOIN users u ON u.id = a.actor_id
               ORDER BY a.created_at DESC, a.rowid DESC LIMIT ? OFFSET ?""", (limit, offset)).fetchall()
        return {"events": [dict(r) for r in rows], "total": total, "limit": limit, "offset": offset}


@route("POST", "/api/admin/jobs/run", roles=ADMIN, tag="Admin",
       summary="Run renewals, SLA scan, checkpoints and e-mail delivery now")
def run_jobs(req: Request):
    return {"result": run_all(req.ctx, force_checkpoints=bool(req.json().get("force_checkpoints")))}
