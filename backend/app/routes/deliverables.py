from app.core import validation as v
from app.core.errors import ValidationError
from app.routes.router import Response, Request, route
from app.services import workflow_service as wf

PRIORITIES = ("LOW", "MEDIUM", "HIGH", "CRITICAL")
STATUSES = ("BACKLOG", "IN_PROGRESS", "IN_REVIEW", "REVISION_REQUESTED", "APPROVED")


@route("GET", "/api/deliverables/{deliverable_id}", tag="Deliverables",
       summary="Deliverable detail: activity, time, attachments, sign-off snapshot")
def get_deliverable(req: Request):
    return {"deliverable": wf.deliverable_detail(req.ctx, req.user, req.params["deliverable_id"])}


@route("PATCH", "/api/deliverables/{deliverable_id}", tag="Deliverables",
       summary="Edit a deliverable (staff, before review); bumps its version")
def patch_deliverable(req: Request):
    body = req.json()
    changes = {}
    if "title" in body:
        changes["title"] = v.text(body, "title", max_len=200)
    if "description" in body:
        changes["description"] = v.text(body, "description", max_len=4000)
    if "priority" in body:
        changes["priority"] = v.choice(body, "priority", PRIORITIES)
    if "estimated_credits" in body:
        changes["estimated_credits"] = v.number(body, "estimated_credits", minimum=0, maximum=100000)
    if "sla_due_at" in body:
        changes["sla_due_at"] = v.iso_datetime(body, "sla_due_at")
    if not changes:
        raise ValidationError("No changes supplied.")
    return {"deliverable": wf.update_deliverable(req.ctx, req.user, req.params["deliverable_id"], changes)}


@route("POST", "/api/deliverables/{deliverable_id}/transition", tag="Deliverables",
       summary="Move a deliverable through the state machine (sign-off debits credits)")
def transition(req: Request):
    body = req.json()
    status = v.choice(body, "status", STATUSES)
    credits = v.number(body, "actual_credits", required=False, minimum=0, maximum=100000)
    note = v.text(body, "note", required=False, max_len=1000)
    return {"deliverable": wf.transition_deliverable(
        req.ctx, req.user, req.params["deliverable_id"], status, actual_credits=credits, note=note,
        ip=req.ip, user_agent=req.user_agent)}


@route("POST", "/api/deliverables/{deliverable_id}/time", status=201, tag="Time",
       summary="Log time against a deliverable (staff)")
def log_time(req: Request):
    body = req.json()
    from datetime import date
    logged_on = v.text(body, "logged_on", required=False, max_len=10) or date.today().isoformat()
    try:
        date.fromisoformat(logged_on)
    except ValueError:
        raise ValidationError("'logged_on' must be YYYY-MM-DD.", {"field": "logged_on"})
    hours = v.number(body, "hours", minimum=0, exclusive_min=True, maximum=24)
    return {"deliverable": wf.log_time(req.ctx, req.user, req.params["deliverable_id"], hours=hours,
                                       note=v.text(body, "note", required=False, max_len=300), logged_on=logged_on)}


@route("DELETE", "/api/time/{entry_id}", tag="Time", summary="Remove your own time entry while work is in progress")
def delete_time(req: Request):
    return {"deliverable": wf.delete_time(req.ctx, req.user, req.params["entry_id"])}


@route("POST", "/api/deliverables/{deliverable_id}/comments", status=201, tag="Collaboration", summary="Comment on a deliverable")
def comment(req: Request):
    wf.add_comment(req.ctx, req.user, req.params["deliverable_id"], v.text(req.json(), "body", max_len=4000))
    return {"message": "Comment added."}


@route("POST", "/api/deliverables/{deliverable_id}/attachments", status=201, tag="Collaboration",
       body_limit=4 * 1024 * 1024, summary="Attach a file (base64 JSON, size-limited)")
def attach(req: Request):
    body = req.json()
    return {"attachment": wf.add_attachment(
        req.ctx, req.user, req.params["deliverable_id"], filename=v.text(body, "filename", max_len=200),
        mime=v.text(body, "mime", required=False, max_len=100), data_b64=v.text(body, "data", max_len=6_000_000))}


@route("GET", "/api/attachments/{attachment_id}", tag="Collaboration", summary="Download an attachment (always as a download)")
def download(req: Request):
    att, data = wf.read_attachment(req.ctx, req.user, req.params["attachment_id"])
    safe = att["filename"].replace('"', "")
    return Response(200, raw=data, content_type="application/octet-stream",
                    headers=[("Content-Disposition", f'attachment; filename="{safe}"'),
                             ("X-Attachment-Sha256", att["sha256"])])


# ---------------------------- Scope-change decisions ----------------------- #
@route("GET", "/api/scope-requests/{request_id}", tag="Scope changes", summary="One scope request (used to deep-link from notifications)")
def get_scope_request(req: Request):
    from app.services.access import load_scope_request
    with req.ctx.db.connect() as conn:
        row, _ = load_scope_request(conn, req.user, req.params["request_id"])
        return {"scope_request": wf.serialize_scope_request(row)}


@route("POST", "/api/scope-requests/{request_id}/quote", tag="Scope changes", summary="Quote a client request (staff)")
def quote(req: Request):
    body = req.json()
    return {"scope_request": wf.quote_scope_request(
        req.ctx, req.user, req.params["request_id"],
        estimated_credits=v.number(body, "estimated_credits", minimum=0, exclusive_min=True, maximum=100000),
        sla_due_at=v.iso_datetime(body, "sla_due_at"))}


@route("POST", "/api/scope-requests/{request_id}/decide", tag="Scope changes",
       summary="Approve or reject a quoted scope change (client/admin)")
def decide(req: Request):
    body = req.json()
    decision = v.choice(body, "decision", ("APPROVE", "REJECT"))
    return {"scope_request": wf.decide_scope_request(
        req.ctx, req.user, req.params["request_id"], approve=decision == "APPROVE",
        note=v.text(body, "note", required=False, max_len=500), ip=req.ip)}


@route("POST", "/api/scope-requests/{request_id}/cancel", tag="Scope changes", summary="Cancel an open scope request")
def cancel(req: Request):
    return {"scope_request": wf.cancel_scope_request(req.ctx, req.user, req.params["request_id"])}
