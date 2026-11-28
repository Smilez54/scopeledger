"""Deliverable lifecycle, scope-change workflow, time tracking, comments, attachments.

All mutating functions open their own ``BEGIN IMMEDIATE`` transaction and re-read
the records *inside* it, so concurrent requests cannot double-debit or skip a guard.
"""
import base64
import binascii
import json
import os
import re
import uuid
from datetime import datetime, timedelta, timezone
from typing import Optional

from app.core.context import AppContext
from app.core.errors import ConflictError, ForbiddenError, NotFoundError, ValidationError
from app.core.security import compute_sha256
from app.services.access import is_staff, load_deliverable, load_retainer, load_scope_request
from app.services.billing_service import (
    assess_debit, check_low_credit, committed_credits, credits_to_usd, parse_dt,
)
from app.services.ledger_service import append_ledger_entry, credit_balance, utc_now
from app.services.notification_service import audit, client_ids, notify, staff_ids
from app.services.sla_service import sla_view

ALLOWED_TRANSITIONS = {
    "BACKLOG": {"IN_PROGRESS"},
    "IN_PROGRESS": {"IN_REVIEW", "BACKLOG"},
    "IN_REVIEW": {"APPROVED", "REVISION_REQUESTED"},
    "REVISION_REQUESTED": {"IN_PROGRESS", "IN_REVIEW"},
    "APPROVED": set(),
}
CLIENT_DECISIONS = {("IN_REVIEW", "APPROVED"), ("IN_REVIEW", "REVISION_REQUESTED")}
EDITABLE_STATES = ("BACKLOG", "IN_PROGRESS", "REVISION_REQUESTED")
MAX_ATTACHMENTS = 20
STATUS_LABELS = {"BACKLOG": "Backlog", "IN_PROGRESS": "In progress", "IN_REVIEW": "In review",
                 "REVISION_REQUESTED": "Revision requested", "APPROVED": "Approved"}


def _id(prefix: str) -> str:
    return f"{prefix}_{uuid.uuid4().hex[:12]}"


def add_activity(conn, deliverable_id: str, actor_id: str, kind: str, body: str) -> None:
    conn.execute(
        "INSERT INTO deliverable_activity (id, deliverable_id, actor_id, kind, body, created_at) VALUES (?, ?, ?, ?, ?, ?)",
        (_id("act"), deliverable_id, actor_id, kind, body, utc_now()),
    )


def serialize_deliverable(row, now: Optional[datetime] = None) -> dict:
    d = dict(row)
    d["sla"] = sla_view(row, now)
    est = float(d["estimated_credits"])
    d["burn_pct"] = round(float(d["actual_credits"]) / est * 100, 1) if est > 0 else 0.0
    return d


# --------------------------------------------------------------------------- #
# Deliverables
# --------------------------------------------------------------------------- #
def create_deliverable(ctx: AppContext, user: dict, retainer_id: str, *, title: str, description: str,
                       priority: str, estimated_credits: float, sla_due_at: str) -> dict:
    if not is_staff(user):
        raise ForbiddenError("Only studio staff can create deliverables. Clients can submit a scope request.")
    with ctx.db.transaction() as conn:
        ret = load_retainer(conn, user, retainer_id)
        if ret["status"] != "ACTIVE":
            raise ConflictError("This retainer is not active.")
        now = datetime.now(timezone.utc)
        did = _id("del")
        conn.execute(
            """INSERT INTO deliverables (id, retainer_id, title, description, priority, status, estimated_credits,
               actual_credits, is_out_of_scope, version, response_due_at, sla_due_at, created_by, created_at, updated_at)
               VALUES (?, ?, ?, ?, ?, 'BACKLOG', ?, 0, 0, 1, ?, ?, ?, ?, ?)""",
            (did, retainer_id, title, description, priority, estimated_credits,
             (now + timedelta(hours=ret["sla_response_hours"])).isoformat(), sla_due_at, user["id"],
             now.isoformat(), now.isoformat()),
        )
        add_activity(conn, did, user["id"], "STATUS", "Deliverable created in BACKLOG")
        balance = credit_balance(conn, retainer_id)
        warnings = []
        if estimated_credits > balance - committed_credits(conn, retainer_id):
            warnings.append("Estimate exceeds uncommitted credits. Starting work may be blocked by the retainer's overage policy.")
        row = conn.execute("SELECT * FROM deliverables WHERE id = ?", (did,)).fetchone()
        out = serialize_deliverable(row)
        out["warnings"] = warnings
        return out


def update_deliverable(ctx: AppContext, user: dict, deliverable_id: str, changes: dict) -> dict:
    if not is_staff(user):
        raise ForbiddenError("Only studio staff can edit deliverables.")
    with ctx.db.transaction() as conn:
        row, ret = load_deliverable(conn, user, deliverable_id)
        if ret["status"] != "ACTIVE":
            raise ConflictError("This retainer is not active.")
        if row["status"] not in EDITABLE_STATES:
            raise ConflictError("Deliverables under review or approved are locked so reviewers see a stable version.")
        diff = {k: v for k, v in changes.items() if row[k] != v}
        if not diff:
            return serialize_deliverable(row)
        sets = ", ".join(f"{k} = ?" for k in diff)
        conn.execute(
            f"UPDATE deliverables SET {sets}, version = version + 1, updated_at = ? WHERE id = ?",
            (*diff.values(), utc_now(), deliverable_id),
        )
        add_activity(conn, deliverable_id, user["id"], "EDIT", "Edited: " + ", ".join(sorted(diff)))
        return serialize_deliverable(conn.execute("SELECT * FROM deliverables WHERE id = ?", (deliverable_id,)).fetchone())


def transition_deliverable(ctx: AppContext, user: dict, deliverable_id: str, next_status: str, *,
                           actual_credits: Optional[float] = None, note: str = "", ip: str = "",
                           user_agent: str = "") -> dict:
    with ctx.db.transaction() as conn:
        row, ret = load_deliverable(conn, user, deliverable_id)  # tenant check happens here
        current = row["status"]
        if next_status not in ALLOWED_TRANSITIONS.get(current, set()):
            raise ConflictError(f"Invalid transition from {current} to {next_status}.")
        is_decision = (current, next_status) in CLIENT_DECISIONS
        allowed = {"CLIENT", "ADMIN"} if is_decision else {"ADMIN", "LEAD"}
        if user["role"] not in allowed:
            raise ForbiddenError(
                "Only the client (or a studio admin) can approve or request revisions."
                if is_decision else "Only studio staff can move work through delivery stages."
            )
        if ret["status"] != "ACTIVE":
            raise ConflictError("This retainer is not active.")
        if actual_credits is not None and next_status != "IN_REVIEW":
            raise ForbiddenError("Credits can only be set by studio staff when submitting for review.")
        if next_status == "REVISION_REQUESTED" and len(note) < 3:
            raise ValidationError("Please describe what needs to change.", {"field": "note"})

        now = utc_now()
        sets = {"status": next_status, "updated_at": now}
        recipients_note = ""

        if current == "BACKLOG" and next_status == "IN_PROGRESS" and ret["overage_policy"] == "HARD_CAP":
            available = credit_balance(conn, ret["id"]) - committed_credits(conn, ret["id"], exclude_deliverable=row["id"])
            if row["estimated_credits"] > available:
                raise ConflictError(
                    "Not enough uncommitted credits to start this deliverable (hard cap). "
                    "Request a scope add-on or ask an admin for a top-up.",
                    {"available": round(available, 2), "estimated": row["estimated_credits"]},
                )
        if next_status == "IN_PROGRESS" and not row["first_response_at"]:
            sets["first_response_at"] = now

        if next_status == "IN_REVIEW":
            logged = conn.execute(
                "SELECT COALESCE(SUM(credits), 0) AS c FROM time_entries WHERE deliverable_id = ?", (row["id"],)
            ).fetchone()["c"]
            credits = actual_credits if actual_credits is not None else (logged if logged > 0 else row["estimated_credits"])
            sets["actual_credits"] = round(float(credits), 4)
            if not row["submitted_at"]:
                sets["submitted_at"] = now
            if not row["first_response_at"]:
                sets["first_response_at"] = now
            recipients_note = f"{sets['actual_credits']:.1f} credits"

        signoff = None
        if next_status == "APPROVED":
            sets["approved_at"] = now
            signoff = _sign_off(ctx, conn, user, row, ret, ip, user_agent)

        conn.execute(
            f"UPDATE deliverables SET {', '.join(f'{k} = ?' for k in sets)} WHERE id = ?",
            (*sets.values(), deliverable_id),
        )
        detail = f"{STATUS_LABELS[current]} → {STATUS_LABELS[next_status]}" + (f" ({recipients_note})" if recipients_note else "")
        if note:
            detail += f": {note}"
        add_activity(conn, deliverable_id, user["id"], "STATUS", detail)
        audit(conn, user["id"], f"deliverable.{next_status.lower()}", deliverable_id, ip)

        link = f"deliverable:{deliverable_id}"
        if next_status == "IN_REVIEW":
            notify(conn, client_ids(conn, ret["org_id"]), "REVIEW_REQUESTED", "Deliverable ready for your review",
                   f"'{row['title']}' was submitted for review.", link, email=True)
        elif next_status == "REVISION_REQUESTED":
            notify(conn, [row["created_by"]] + staff_ids(conn, admins_only=True), "REVISION_REQUESTED",
                   "Revision requested", f"'{row['title']}': {note}", link, email=True, exclude=user["id"])
        elif next_status == "APPROVED":
            notify(conn, [row["created_by"]] + staff_ids(conn, admins_only=True), "APPROVED", "Deliverable signed off",
                   f"'{row['title']}' was approved by {user['full_name']}.", link, email=True, exclude=user["id"])
            check_low_credit(ctx, conn, ret["id"])
            if signoff and signoff["overage_credits"] > 0:
                notify(conn, staff_ids(conn) + client_ids(conn, ret["org_id"]), "OVERAGE", "Retainer overage recorded",
                       f"'{row['title']}' pushed the retainer {signoff['overage_credits']:.1f} credits over its balance "
                       f"(policy: {ret['overage_policy']}).", link, email=True)

        out = serialize_deliverable(conn.execute("SELECT * FROM deliverables WHERE id = ?", (deliverable_id,)).fetchone())
        if signoff:
            out["signoff"] = signoff
        return out


def _sign_off(ctx: AppContext, conn, user: dict, row, ret, ip: str, user_agent: str) -> dict:
    credits = round(float(row["actual_credits"]), 4)
    balance = credit_balance(conn, ret["id"])
    assessment = assess_debit(ret, balance, credits)  # raises on HARD_CAP shortfall
    attachments = [
        {"id": a["id"], "filename": a["filename"], "sha256": a["sha256"]}
        for a in conn.execute("SELECT id, filename, sha256 FROM attachments WHERE deliverable_id = ? ORDER BY created_at", (row["id"],))
    ]
    snapshot = {
        "deliverable_id": row["id"], "retainer_id": ret["id"], "title": row["title"],
        "description": row["description"], "priority": row["priority"], "version": row["version"],
        "estimated_credits": row["estimated_credits"], "actual_credits": credits,
        "sla_due_at": row["sla_due_at"], "scope_request_id": row["scope_request_id"],
        "attachments": attachments, "signed_by": user["id"], "signed_role": user["role"],
        "signed_at": utc_now(),
    }
    snapshot_json = json.dumps(snapshot, sort_keys=True, separators=(",", ":"), ensure_ascii=True)
    snapshot_hash = compute_sha256(snapshot_json)
    signoff_id = _id("sig")
    on_behalf = user["role"] == "ADMIN"
    conn.execute(
        """INSERT INTO signoffs (id, deliverable_id, retainer_id, signer_id, signer_role, on_behalf, snapshot_json,
           snapshot_hash, ip, user_agent, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
        (signoff_id, row["id"], ret["id"], user["id"], user["role"], int(on_behalf), snapshot_json, snapshot_hash,
         ip, (user_agent or "")[:300], utc_now()),
    )
    meta = {"signoff_id": signoff_id, "snapshot_hash": snapshot_hash, "signer_role": user["role"], "on_behalf": on_behalf}
    append_ledger_entry(
        ctx, conn, retainer_id=ret["id"], deliverable_id=row["id"], entry_type="SIGN_OFF", credits_delta=0,
        actor_id=user["id"], note=f"Sign-off recorded for '{row['title']}' (v{row['version']})", metadata=meta,
    )
    if credits > 0:
        append_ledger_entry(
            ctx, conn, retainer_id=ret["id"], deliverable_id=row["id"], entry_type="DEBIT", credits_delta=-credits,
            amount_usd=credits_to_usd(ret, credits), actor_id=user["id"],
            note=f"Sign-off debit for '{row['title']}'",
            metadata={**meta, "overage_credits": assessment["overage_credits"]},
        )
    if assessment["overage_credits"] > 0 and ret["overage_policy"] == "BILL":
        append_ledger_entry(
            ctx, conn, retainer_id=ret["id"], deliverable_id=row["id"], entry_type="OVERAGE", credits_delta=0,
            amount_usd=assessment["overage_usd"], actor_id=user["id"],
            note=f"Billable overage of {assessment['overage_credits']:.2f} credits on '{row['title']}'",
            metadata={"overage_credits": assessment["overage_credits"], "signoff_id": signoff_id},
        )
    return {"id": signoff_id, "snapshot_hash": snapshot_hash, "overage_credits": assessment["overage_credits"],
            "overage_usd": assessment["overage_usd"], "on_behalf": on_behalf}


# --------------------------------------------------------------------------- #
# Scope-change requests
# --------------------------------------------------------------------------- #
def serialize_scope_request(row) -> dict:
    d = dict(row)
    d["billable_usd"] = None
    return d


def create_scope_request(ctx: AppContext, user: dict, retainer_id: str, *, title: str, description: str,
                         priority: str, estimated_credits: Optional[float], sla_due_at: Optional[str]) -> dict:
    with ctx.db.transaction() as conn:
        ret = load_retainer(conn, user, retainer_id)
        if ret["status"] != "ACTIVE":
            raise ConflictError("This retainer is not active.")
        staff = is_staff(user)
        if staff and (not estimated_credits or not sla_due_at):
            raise ValidationError("Studio-initiated requests need 'estimated_credits' and 'sla_due_at'.")
        status = "PENDING" if staff else "REQUESTED"
        rid = _id("scr")
        now = utc_now()
        conn.execute(
            """INSERT INTO scope_requests (id, retainer_id, title, description, priority, estimated_credits, sla_due_at,
               status, requested_by, quoted_by, created_at, quoted_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (rid, retainer_id, title, description, priority, estimated_credits if staff else None,
             sla_due_at if staff else None, status, user["id"], user["id"] if staff else None, now, now if staff else None),
        )
        append_ledger_entry(
            ctx, conn, retainer_id=retainer_id, entry_type="SCOPE_REQUEST", credits_delta=0, actor_id=user["id"],
            note=f"Scope request {'quoted' if staff else 'submitted'}: '{title}'",
            metadata={"scope_request_id": rid, "stage": status, "estimated_credits": estimated_credits if staff else None},
        )
        if staff:
            notify(conn, client_ids(conn, ret["org_id"]), "SCOPE_QUOTE", "Scope change awaiting your approval",
                   f"'{title}' was quoted at {estimated_credits:.1f} credits "
                   f"(${credits_to_usd(ret, estimated_credits):,.2f}).", f"scope:{rid}", email=True)
        else:
            notify(conn, staff_ids(conn), "SCOPE_REQUESTED", "New client request needs a quote",
                   f"{user['full_name']} requested: '{title}'.", f"scope:{rid}", email=True)
        return serialize_scope_request(conn.execute("SELECT * FROM scope_requests WHERE id = ?", (rid,)).fetchone())


def quote_scope_request(ctx: AppContext, user: dict, request_id: str, *, estimated_credits: float, sla_due_at: str) -> dict:
    if not is_staff(user):
        raise ForbiddenError("Only studio staff can quote scope requests.")
    with ctx.db.transaction() as conn:
        req, ret = load_scope_request(conn, user, request_id)
        if req["status"] not in ("REQUESTED", "PENDING"):
            raise ConflictError(f"A {req['status'].lower()} request cannot be quoted.")
        conn.execute(
            "UPDATE scope_requests SET estimated_credits = ?, sla_due_at = ?, status = 'PENDING', quoted_by = ?, quoted_at = ? WHERE id = ?",
            (estimated_credits, sla_due_at, user["id"], utc_now(), request_id),
        )
        append_ledger_entry(
            ctx, conn, retainer_id=ret["id"], entry_type="SCOPE_REQUEST", credits_delta=0, actor_id=user["id"],
            note=f"Scope request quoted: '{req['title']}'",
            metadata={"scope_request_id": request_id, "stage": "PENDING", "estimated_credits": estimated_credits},
        )
        notify(conn, client_ids(conn, ret["org_id"]), "SCOPE_QUOTE", "Scope change awaiting your approval",
               f"'{req['title']}' was quoted at {estimated_credits:.1f} credits "
               f"(${credits_to_usd(ret, estimated_credits):,.2f}).", f"scope:{request_id}", email=True)
        return serialize_scope_request(conn.execute("SELECT * FROM scope_requests WHERE id = ?", (request_id,)).fetchone())


def decide_scope_request(ctx: AppContext, user: dict, request_id: str, *, approve: bool, note: str, ip: str = "") -> dict:
    if user["role"] not in ("CLIENT", "ADMIN"):
        raise ForbiddenError("Only the client (or a studio admin) can decide on a scope change.")
    with ctx.db.transaction() as conn:
        req, ret = load_scope_request(conn, user, request_id)
        if req["status"] != "PENDING":
            raise ConflictError(f"This request is {req['status'].lower()} and can no longer be decided.")
        if ret["status"] != "ACTIVE":
            raise ConflictError("This retainer is not active.")
        if not approve and len(note) < 3:
            raise ValidationError("Please give a short reason for rejecting.", {"field": "note"})
        now = utc_now()
        on_behalf = user["role"] == "ADMIN"
        meta = {"scope_request_id": request_id, "decision": "APPROVED" if approve else "REJECTED", "on_behalf": on_behalf}
        deliverable_id = None
        if approve:
            deliverable_id = _id("del")
            created = datetime.now(timezone.utc)
            conn.execute(
                """INSERT INTO deliverables (id, retainer_id, title, description, priority, status, estimated_credits,
                   actual_credits, is_out_of_scope, scope_request_id, version, response_due_at, sla_due_at, created_by,
                   created_at, updated_at) VALUES (?, ?, ?, ?, ?, 'BACKLOG', ?, 0, 1, ?, 1, ?, ?, ?, ?, ?)""",
                (deliverable_id, ret["id"], req["title"], req["description"], req["priority"], req["estimated_credits"],
                 request_id, (created + timedelta(hours=ret["sla_response_hours"])).isoformat(), req["sla_due_at"],
                 req["requested_by"], created.isoformat(), created.isoformat()),
            )
            add_activity(conn, deliverable_id, user["id"], "STATUS", "Created from approved scope change")
            usd = credits_to_usd(ret, req["estimated_credits"])
            append_ledger_entry(
                ctx, conn, retainer_id=ret["id"], deliverable_id=deliverable_id, entry_type="SCOPE_CHANGE_ADDON",
                credits_delta=req["estimated_credits"], amount_usd=usd, actor_id=user["id"],
                note=f"Client-approved scope add-on: '{req['title']}'", metadata={**meta, "billable_usd": usd},
            )
        else:
            append_ledger_entry(
                ctx, conn, retainer_id=ret["id"], entry_type="SCOPE_DECISION", credits_delta=0, actor_id=user["id"],
                note=f"Scope request rejected: '{req['title']}'", metadata={**meta, "reason": note[:200]},
            )
        conn.execute(
            "UPDATE scope_requests SET status = ?, decided_by = ?, decision_note = ?, decided_at = ?, deliverable_id = ? WHERE id = ?",
            ("APPROVED" if approve else "REJECTED", user["id"], note, now, deliverable_id, request_id),
        )
        audit(conn, user["id"], f"scope.{'approved' if approve else 'rejected'}", request_id, ip)
        notify(conn, [req["requested_by"], req["quoted_by"] or ""] + staff_ids(conn, admins_only=True), "SCOPE_DECISION",
               f"Scope change {'approved' if approve else 'rejected'}", f"'{req['title']}' was "
               f"{'approved' if approve else 'rejected'} by {user['full_name']}.", f"scope:{request_id}", email=True,
               exclude=user["id"])
        return serialize_scope_request(conn.execute("SELECT * FROM scope_requests WHERE id = ?", (request_id,)).fetchone())


def cancel_scope_request(ctx: AppContext, user: dict, request_id: str) -> dict:
    with ctx.db.transaction() as conn:
        req, ret = load_scope_request(conn, user, request_id)
        if req["status"] not in ("REQUESTED", "PENDING"):
            raise ConflictError(f"A {req['status'].lower()} request cannot be cancelled.")
        if req["requested_by"] != user["id"] and user["role"] != "ADMIN":
            raise ForbiddenError("Only the requester or an admin can cancel this request.")
        conn.execute("UPDATE scope_requests SET status = 'CANCELLED', decided_by = ?, decided_at = ? WHERE id = ?",
                     (user["id"], utc_now(), request_id))
        append_ledger_entry(
            ctx, conn, retainer_id=ret["id"], entry_type="SCOPE_DECISION", credits_delta=0, actor_id=user["id"],
            note=f"Scope request cancelled: '{req['title']}'",
            metadata={"scope_request_id": request_id, "decision": "CANCELLED"},
        )
        return serialize_scope_request(conn.execute("SELECT * FROM scope_requests WHERE id = ?", (request_id,)).fetchone())


# --------------------------------------------------------------------------- #
# Time tracking, comments, attachments
# --------------------------------------------------------------------------- #
def log_time(ctx: AppContext, user: dict, deliverable_id: str, *, hours: float, note: str, logged_on: str) -> dict:
    if not is_staff(user):
        raise ForbiddenError("Only studio staff can log time.")
    with ctx.db.transaction() as conn:
        row, ret = load_deliverable(conn, user, deliverable_id)
        if ret["status"] != "ACTIVE":
            raise ConflictError("This retainer is not active.")
        if row["status"] not in ("IN_PROGRESS", "REVISION_REQUESTED"):
            raise ConflictError("Time can only be logged while a deliverable is in progress or in revision.")
        credits = round(hours * float(ret["credits_per_hour"]), 4)
        conn.execute(
            "INSERT INTO time_entries (id, deliverable_id, retainer_id, user_id, hours, credits, note, logged_on, created_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (_id("tme"), deliverable_id, ret["id"], user["id"], hours, credits, note, logged_on, utc_now()),
        )
        total = conn.execute("SELECT SUM(credits) AS c FROM time_entries WHERE deliverable_id = ?", (deliverable_id,)).fetchone()["c"]
        conn.execute("UPDATE deliverables SET actual_credits = ?, updated_at = ? WHERE id = ?",
                     (round(float(total), 4), utc_now(), deliverable_id))
        add_activity(conn, deliverable_id, user["id"], "TIME", f"Logged {hours:g}h ({credits:g} credits)" + (f": {note}" if note else ""))
        return serialize_deliverable(conn.execute("SELECT * FROM deliverables WHERE id = ?", (deliverable_id,)).fetchone())


def delete_time(ctx: AppContext, user: dict, entry_id: str) -> dict:
    with ctx.db.transaction() as conn:
        te = conn.execute("SELECT * FROM time_entries WHERE id = ?", (entry_id,)).fetchone()
        if not te:
            raise NotFoundError("Time entry not found.")
        row, ret = load_deliverable(conn, user, te["deliverable_id"])
        if not is_staff(user) or (te["user_id"] != user["id"] and user["role"] != "ADMIN"):
            raise ForbiddenError("You can only remove your own time entries.")
        if row["status"] not in ("IN_PROGRESS", "REVISION_REQUESTED"):
            raise ConflictError("Time entries are locked once work is submitted.")
        conn.execute("DELETE FROM time_entries WHERE id = ?", (entry_id,))
        total = conn.execute("SELECT COALESCE(SUM(credits), 0) AS c FROM time_entries WHERE deliverable_id = ?",
                             (row["id"],)).fetchone()["c"]
        conn.execute("UPDATE deliverables SET actual_credits = ?, updated_at = ? WHERE id = ?",
                     (round(float(total), 4), utc_now(), row["id"]))
        add_activity(conn, row["id"], user["id"], "TIME", f"Removed a {te['hours']:g}h time entry")
        return serialize_deliverable(conn.execute("SELECT * FROM deliverables WHERE id = ?", (row["id"],)).fetchone())


def add_comment(ctx: AppContext, user: dict, deliverable_id: str, body: str) -> None:
    with ctx.db.transaction() as conn:
        row, ret = load_deliverable(conn, user, deliverable_id)
        add_activity(conn, deliverable_id, user["id"], "COMMENT", body)
        link = f"deliverable:{deliverable_id}"
        if is_staff(user):
            if not row["first_response_at"] and row["status"] != "APPROVED":
                conn.execute("UPDATE deliverables SET first_response_at = ? WHERE id = ?", (utc_now(), deliverable_id))
            notify(conn, client_ids(conn, ret["org_id"]), "COMMENT", f"New comment on '{row['title']}'",
                   f"{user['full_name']}: {body[:140]}", link)
        else:
            notify(conn, [row["created_by"]] + staff_ids(conn, admins_only=True), "COMMENT",
                   f"New comment on '{row['title']}'", f"{user['full_name']}: {body[:140]}", link, exclude=user["id"])


_FILENAME_CLEAN = re.compile(r"[^\w.\- ()]+", re.UNICODE)


def add_attachment(ctx: AppContext, user: dict, deliverable_id: str, *, filename: str, mime: str, data_b64: str) -> dict:
    try:
        data = base64.b64decode(data_b64, validate=True)
    except (binascii.Error, ValueError):
        raise ValidationError("Attachment data must be valid base64.", {"field": "data"})
    if not data:
        raise ValidationError("Attachment is empty.", {"field": "data"})
    if len(data) > ctx.settings.max_upload_bytes:
        raise ValidationError(f"Attachment exceeds the {ctx.settings.max_upload_bytes // 1024} KB limit.", {"field": "data"})
    clean = _FILENAME_CLEAN.sub("_", os.path.basename(filename.replace("\\", "/"))).strip(" .")[:120] or "attachment"
    with ctx.db.transaction() as conn:
        row, ret = load_deliverable(conn, user, deliverable_id)
        if row["status"] == "APPROVED":
            raise ConflictError("Approved deliverables are locked.")
        count = conn.execute("SELECT COUNT(*) FROM attachments WHERE deliverable_id = ?", (deliverable_id,)).fetchone()[0]
        if count >= MAX_ATTACHMENTS:
            raise ConflictError(f"A deliverable can hold at most {MAX_ATTACHMENTS} attachments.")
        storage_name = uuid.uuid4().hex
        (ctx.settings.upload_dir / storage_name).write_bytes(data)
        aid = _id("att")
        conn.execute(
            "INSERT INTO attachments (id, deliverable_id, filename, mime, size, sha256, storage_name, uploaded_by, created_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (aid, deliverable_id, clean, (mime or "application/octet-stream")[:100], len(data),
             compute_sha256_bytes(data), storage_name, user["id"], utc_now()),
        )
        add_activity(conn, deliverable_id, user["id"], "ATTACHMENT", f"Attached {clean} ({len(data) // 1024 or 1} KB)")
        return {"id": aid, "filename": clean, "size": len(data), "sha256": compute_sha256_bytes(data)}


def compute_sha256_bytes(data: bytes) -> str:
    import hashlib
    return hashlib.sha256(data).hexdigest()


def read_attachment(ctx: AppContext, user: dict, attachment_id: str):
    with ctx.db.connect() as conn:
        att = conn.execute("SELECT * FROM attachments WHERE id = ?", (attachment_id,)).fetchone()
        if not att:
            raise NotFoundError("Attachment not found.")
        load_deliverable(conn, user, att["deliverable_id"])
    path = ctx.settings.upload_dir / att["storage_name"]
    if not path.is_file():
        raise NotFoundError("Attachment file is missing.")
    return att, path.read_bytes()


# --------------------------------------------------------------------------- #
# Detail view
# --------------------------------------------------------------------------- #
def deliverable_detail(ctx: AppContext, user: dict, deliverable_id: str) -> dict:
    with ctx.db.connect() as conn:
        row, ret = load_deliverable(conn, user, deliverable_id)
        out = serialize_deliverable(row)
        out["activity"] = [dict(r) for r in conn.execute(
            """SELECT a.id, a.kind, a.body, a.created_at, u.full_name AS actor_name, u.role AS actor_role
               FROM deliverable_activity a JOIN users u ON u.id = a.actor_id
               WHERE a.deliverable_id = ? ORDER BY a.created_at ASC, a.rowid ASC""", (deliverable_id,))]
        out["time_entries"] = [dict(r) for r in conn.execute(
            """SELECT t.id, t.hours, t.credits, t.note, t.logged_on, t.user_id, u.full_name AS user_name
               FROM time_entries t JOIN users u ON u.id = t.user_id WHERE t.deliverable_id = ? ORDER BY t.created_at""",
            (deliverable_id,))]
        out["attachments"] = [dict(r) for r in conn.execute(
            "SELECT id, filename, mime, size, sha256, created_at FROM attachments WHERE deliverable_id = ? ORDER BY created_at",
            (deliverable_id,))]
        so = conn.execute(
            "SELECT s.*, u.full_name AS signer_name FROM signoffs s JOIN users u ON u.id = s.signer_id "
            "WHERE s.deliverable_id = ? ORDER BY s.created_at DESC LIMIT 1", (deliverable_id,)).fetchone()
        if so:
            d = dict(so)
            d["snapshot"] = json.loads(d.pop("snapshot_json"))
            out["signoff"] = d
        out["retainer"] = {"id": ret["id"], "title": ret["title"], "credits_per_hour": ret["credits_per_hour"],
                           "hourly_rate_usd": ret["hourly_rate_usd"], "status": ret["status"]}
        return out
