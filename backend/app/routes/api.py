import json
import math
import uuid
import base64
import csv
import io
from datetime import datetime, timezone, timedelta
from typing import Any

from app.core.errors import ConflictError, ForbiddenError, NotFoundError, UnauthorizedError, ValidationError
from app.core.security import create_access_token, decode_access_token, hash_password, verify_password, compute_sha256
from app.db.database import Database
from app.services.ledger_service import append_ledger_entry, transition_deliverable, verify_ledger_chain, utc_now


def parse_body(environ: dict[str, Any]) -> dict[str, Any]:
    try:
        content_length = int(environ.get("CONTENT_LENGTH") or 0)
    except (ValueError, TypeError):
        content_length = 0
    if content_length == 0:
        return {}
    body_bytes = environ["wsgi.input"].read(content_length)
    if not body_bytes:
        return {}
    try:
        return json.loads(body_bytes.decode("utf-8"))
    except Exception as exc:
        raise ValidationError("Invalid JSON payload.") from exc


def get_current_user(environ: dict[str, Any], db: Database) -> dict[str, Any]:
    auth_header = environ.get("HTTP_AUTHORIZATION", "")
    if not auth_header.startswith("Bearer "):
        raise UnauthorizedError("Missing or invalid authorization header.")
    token = auth_header[7:].strip()
    settings = environ["scopeledger.settings"]
    claims = decode_access_token(token, settings.secret_key)
    user_id = claims.get("sub")
    if not user_id:
        raise UnauthorizedError("Invalid token claims.")

    with db.connect() as conn:
        row = conn.execute("SELECT * FROM users WHERE id = ?", (user_id,)).fetchone()
        if not row:
            raise UnauthorizedError("User no longer exists.")
        return dict(row)


def handle_api_request(environ: dict[str, Any], db: Database, path: str, method: str) -> tuple[int, dict[str, Any], Any]:
    settings = environ["scopeledger.settings"]

    if method == "GET" and path == "/api/health":
        return 200, {"Content-Type": "application/json"}, {"status": "healthy", "service": "scopeledger-api"}

    if method == "POST" and path == "/api/auth/login":
        body = parse_body(environ)
        email = body.get("email", "").strip().lower()
        password = body.get("password", "")
        if not email or not password:
            raise ValidationError("Email and password are required.")

        with db.connect() as conn:
            user = conn.execute("SELECT * FROM users WHERE email = ?", (email,)).fetchone()
            if not user or not verify_password(password, user["password_hash"]):
                raise UnauthorizedError("Invalid email or password.")

            token = create_access_token(
                {"sub": user["id"], "role": user["role"], "email": user["email"]},
                settings.secret_key,
                settings.token_ttl_seconds,
            )
            return 200, {"Content-Type": "application/json"}, {
                "access_token": token,
                "token_type": "bearer",
                "user": {
                    "id": user["id"],
                    "email": user["email"],
                    "full_name": user["full_name"],
                    "role": user["role"],
                    "organization": user["organization"],
                },
            }

    current_user = get_current_user(environ, db)

    if method == "GET" and path == "/api/auth/me":
        return 200, {"Content-Type": "application/json"}, {"user": current_user}

    if method == "POST" and path == "/api/auth/reset-password":
        body = parse_body(environ)
        current_password = str(body.get("current_password", ""))
        new_password = str(body.get("new_password", "")).strip()
        if not current_password or not new_password:
            raise ValidationError("Current password and new password are required.")
        if len(new_password) < 12:
            raise ValidationError("New password must be at least 12 characters.")

        with db.connect() as conn:
            user = conn.execute("SELECT * FROM users WHERE id = ?", (current_user["id"],)).fetchone()
            if not verify_password(current_password, user["password_hash"]):
                raise UnauthorizedError("Current password is incorrect.")

            new_hash = hash_password(new_password)
            conn.execute("UPDATE users SET password_hash = ? WHERE id = ?", (new_hash, current_user["id"]))
            return 200, {"Content-Type": "application/json"}, {"message": "Password updated successfully."}

    if method == "GET" and path == "/api/retainers":
        with db.connect() as conn:
            query = "SELECT * FROM retainers"
            params = ()
            if current_user["role"] == "CLIENT":
                query += " WHERE client_org = ?"
                params = (current_user["organization"],)
            retainers = [dict(r) for r in conn.execute(query, params).fetchall()]
            
            results = []
            for ret in retainers:
                ledger_rows = conn.execute(
                    "SELECT credits_delta FROM ledger_entries WHERE retainer_id = ?",
                    (ret["id"],),
                ).fetchall()
                balance = sum(float(row["credits_delta"]) for row in ledger_rows)
                ret_copy = dict(ret)
                ret_copy["credit_balance"] = round(balance, 2)
                results.append(ret_copy)
            return 200, {"Content-Type": "application/json"}, {"retainers": results}

    if method == "GET" and path.startswith("/api/retainers/") and path.endswith("/deliverables"):
        retainer_id = path.split("/")[3]
        with db.connect() as conn:
            ret = conn.execute("SELECT * FROM retainers WHERE id = ?", (retainer_id,)).fetchone()
            if not ret:
                raise NotFoundError("Retainer not found.")
            if current_user["role"] == "CLIENT" and ret["client_org"] != current_user["organization"]:
                raise ForbiddenError("Access denied to this retainer.")
            deliverables = [
                dict(d)
                for d in conn.execute(
                    "SELECT * FROM deliverables WHERE retainer_id = ? ORDER BY updated_at DESC",
                    (retainer_id,),
                ).fetchall()
            ]
            now = datetime.now(timezone.utc)
            for deliverable in deliverables:
                try:
                    due_at = datetime.fromisoformat(deliverable["sla_due_at"].replace("Z", "+00:00"))
                except (TypeError, ValueError):
                    deliverable["sla_status"] = "INVALID"
                    continue
                if deliverable["status"] in ("APPROVED",):
                    deliverable["sla_status"] = "COMPLETE"
                elif due_at <= now:
                    deliverable["sla_status"] = "BREACHED"
                    existing = conn.execute(
                        "SELECT id FROM sla_events WHERE deliverable_id = ? AND event_type = 'BREACHED'",
                        (deliverable["id"],),
                    ).fetchone()
                    if not existing:
                        conn.execute(
                            "INSERT INTO sla_events "
                            "(id,deliverable_id,retainer_id,event_type,due_at,recorded_at,actor_id) "
                            "VALUES (?, ?, ?, 'BREACHED', ?, ?, NULL)",
                            (
                                f"sla_{uuid.uuid4().hex[:12]}",
                                deliverable["id"],
                                retainer_id,
                                deliverable["sla_due_at"],
                                now.isoformat(),
                            ),
                        )
                        conn.execute(
                            "INSERT INTO notifications "
                            "(id,user_id,title,message,type,is_read,created_at) "
                            "SELECT ?, id, 'SLA breach', ?, 'SLA_BREACH', 0, ? "
                            "FROM users WHERE organization = ?",
                            (
                                f"not_{uuid.uuid4().hex[:12]}",
                                f"Deliverable '{deliverable['title']}' has breached its SLA",
                                now.isoformat(),
                                ret["client_org"],
                            ),
                        )
                elif (due_at - now).total_seconds() <= ret["sla_response_hours"] * 3600:
                    deliverable["sla_status"] = "DUE_SOON"
                else:
                    deliverable["sla_status"] = "ON_TRACK"
            return 200, {"Content-Type": "application/json"}, {"deliverables": deliverables}

    if method == "POST" and path.startswith("/api/retainers/") and path.endswith("/deliverables"):
        retainer_id = path.split("/")[3]
        body = parse_body(environ)
        title = str(body.get("title", "")).strip()
        description = str(body.get("description", "")).strip()
        priority = str(body.get("priority", "MEDIUM")).strip().upper()
        try:
            estimated_credits = float(body.get("estimated_credits", 10.0))
        except (TypeError, ValueError) as exc:
            raise ValidationError("Estimated credits must be a number.") from exc
        sla_due_at = str(body.get("sla_due_at", "")).strip()
        is_out_of_scope = 1 if body.get("is_out_of_scope", 0) in (1, True, "1", "true") else 0

        if not title or not description or not sla_due_at:
            raise ValidationError("Title, description, and SLA due date are required.")
        try:
            datetime.fromisoformat(sla_due_at.replace("Z", "+00:00"))
        except ValueError as exc:
            raise ValidationError("SLA due date is invalid.") from exc
        if priority not in ("LOW", "MEDIUM", "HIGH", "CRITICAL"):
            raise ValidationError("Priority must be LOW, MEDIUM, HIGH, or CRITICAL.")
        if not math.isfinite(estimated_credits) or estimated_credits < 0:
            raise ValidationError("Estimated credits must be zero or greater.")
        if current_user["role"] == "CLIENT":
            is_out_of_scope = 1
            estimated_credits = 0.0

        del_id = f"del_{uuid.uuid4().hex[:12]}"
        now = utc_now()

        with db.connect() as conn:
            retainer = conn.execute("SELECT * FROM retainers WHERE id = ?", (retainer_id,)).fetchone()
            if not retainer:
                raise NotFoundError("Retainer not found.")
            if current_user["role"] == "CLIENT" and retainer["client_org"] != current_user["organization"]:
                raise ForbiddenError("Access denied to this retainer.")

            conn.execute("BEGIN IMMEDIATE")
            try:
                conn.execute(
                    """
                    INSERT INTO deliverables
                    (id, retainer_id, title, description, priority, status, estimated_credits, actual_credits, is_out_of_scope, sla_due_at, created_by, updated_at, scope_status, scope_requested_at)
                    VALUES (?, ?, ?, ?, ?, 'BACKLOG', ?, 0.0, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        del_id,
                        retainer_id,
                        title,
                        description,
                        priority,
                        estimated_credits,
                        is_out_of_scope,
                        sla_due_at,
                        current_user["id"],
                        now,
                        "PENDING_APPROVAL" if is_out_of_scope else "APPROVED",
                        now if is_out_of_scope else None,
                    ),
                )
                if is_out_of_scope:
                    conn.execute(
                        "INSERT INTO notifications (id,user_id,title,message,type,is_read,created_at) "
                        "SELECT ?, id, 'Scope change requested', ?, 'SCOPE_REQUEST', 0, ? "
                        "FROM users WHERE organization = ? AND role = 'CLIENT'",
                        (
                            f"not_{uuid.uuid4().hex[:12]}",
                            f"{title} requires approval",
                            now,
                            retainer["client_org"],
                        ),
                    )
                conn.execute("COMMIT")
            except Exception:
                conn.execute("ROLLBACK")
                raise

            created = conn.execute("SELECT * FROM deliverables WHERE id = ?", (del_id,)).fetchone()
            return 201, {"Content-Type": "application/json"}, {"deliverable": dict(created)}

    if method == "DELETE" and path.startswith("/api/deliverables/"):
        deliverable_id = path.split("/")[3]
        with db.connect() as conn:
            row = conn.execute("SELECT * FROM deliverables WHERE id = ?", (deliverable_id,)).fetchone()
            if not row:
                raise NotFoundError("Deliverable not found.")
            retainer = conn.execute(
                "SELECT * FROM retainers WHERE id = ?",
                (row["retainer_id"],),
            ).fetchone()
            if current_user["role"] == "CLIENT":
                if (
                    retainer["client_org"] != current_user["organization"]
                    or row["created_by"] != current_user["id"]
                    or row["scope_status"] != "PENDING_APPROVAL"
                ):
                    raise ForbiddenError("Clients can only withdraw their own pending scope requests.")
            elif current_user["role"] not in ("ADMIN", "LEAD"):
                raise ForbiddenError("Only studio team members can delete deliverables.")

            if row["status"] == "APPROVED" or row["approval_snapshot_id"]:
                raise ValidationError("Approved deliverables and their approval records cannot be deleted.")
            if conn.execute(
                "SELECT 1 FROM ledger_entries WHERE deliverable_id = ? LIMIT 1",
                (deliverable_id,),
            ).fetchone():
                raise ValidationError("Deliverables recorded in the ledger cannot be deleted.")

            conn.execute("DELETE FROM deliverables WHERE id = ?", (deliverable_id,))
            return 200, {"Content-Type": "application/json"}, {"message": "Deliverable deleted."}

    if method == "POST" and path.startswith("/api/deliverables/") and path.endswith("/transition"):
        parts = path.split("/")
        deliverable_id = parts[3]
        body = parse_body(environ)
        next_status = body.get("status", "")
        actual_credits = body.get("actual_credits")

        with db.connect() as conn:
            updated = transition_deliverable(
                conn,
                deliverable_id=deliverable_id,
                next_status=next_status,
                actor=current_user,
                actual_credits=float(actual_credits) if actual_credits is not None else None,
            )
            return 200, {"Content-Type": "application/json"}, {"deliverable": updated}

    if method == "POST" and path.startswith("/api/deliverables/") and path.endswith("/scope-cost"):
        deliverable_id = path.split("/")[3]
        if current_user["role"] not in ("ADMIN", "LEAD"):
            raise ForbiddenError("Only studio team members can set scope costs.")
        body = parse_body(environ)
        try:
            credits = float(body.get("estimated_credits", 0))
        except (TypeError, ValueError) as exc:
            raise ValidationError("Estimated credits must be a number.") from exc
        if not math.isfinite(credits) or credits < 0:
            raise ValidationError("Estimated credits must be zero or greater.")
        with db.connect() as conn:
            row = conn.execute("SELECT * FROM deliverables WHERE id = ?", (deliverable_id,)).fetchone()
            if not row:
                raise NotFoundError("Deliverable not found.")
            retainer = conn.execute("SELECT * FROM retainers WHERE id = ?", (row["retainer_id"],)).fetchone()
            conn.execute(
                "UPDATE deliverables SET estimated_credits = ?, updated_at = ? WHERE id = ?",
                (credits, utc_now(), deliverable_id),
            )
            return 200, {"Content-Type": "application/json"}, {
                "message": "Scope cost updated.",
                "estimated_credits": credits,
                "dollar_value": round(credits * float(retainer["hourly_rate_usd"]), 2),
            }

    if method == "POST" and path.startswith("/api/deliverables/") and path.endswith("/scope-decision"):
        deliverable_id = path.split("/")[3]
        body = parse_body(environ)
        decision = str(body.get("decision", "")).strip().upper()
        if decision not in ("APPROVED", "REJECTED"):
            raise ValidationError("Decision must be APPROVED or REJECTED.")
        with db.connect() as conn:
            row = conn.execute("SELECT * FROM deliverables WHERE id = ?", (deliverable_id,)).fetchone()
            if not row:
                raise NotFoundError("Deliverable not found.")
            retainer = conn.execute("SELECT * FROM retainers WHERE id = ?", (row["retainer_id"],)).fetchone()
            if current_user["role"] != "CLIENT" or retainer["client_org"] != current_user["organization"]:
                raise ForbiddenError("Only the authorized client can decide on this scope change.")
            if row["is_out_of_scope"] != 1 or row["scope_status"] != "PENDING_APPROVAL":
                raise ConflictError("This deliverable has no pending scope approval.")

            now = utc_now()
            credits = float(row["estimated_credits"])
            conn.execute("BEGIN IMMEDIATE")
            try:
                snapshot_id = f"aps_{uuid.uuid4().hex[:12]}"
                snapshot = {
                    "deliverable_id": deliverable_id,
                    "retainer_id": row["retainer_id"],
                    "title": row["title"],
                    "description": row["description"],
                    "priority": row["priority"],
                    "credits": round(credits, 4),
                    "hourly_rate_usd": float(retainer["hourly_rate_usd"]),
                    "approved_by": current_user["id"],
                    "approved_at": now,
                    "decision": decision,
                }
                snapshot_hash = compute_sha256(json.dumps(snapshot, sort_keys=True))
                conn.execute(
                    """
                    INSERT INTO approval_snapshots
                    (id, deliverable_id, retainer_id, title, description, priority, credits, hourly_rate_usd,
                     snapshot_hash, approved_by, approved_at, decision)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        snapshot_id, deliverable_id, row["retainer_id"], row["title"], row["description"],
                        row["priority"], credits, float(retainer["hourly_rate_usd"]), snapshot_hash,
                        current_user["id"], now, decision,
                    ),
                )
                conn.execute(
                    "UPDATE deliverables SET scope_status = ?, approval_snapshot_id = ?, updated_at = ?, status = ? "
                    "WHERE id = ?",
                    (
                        decision,
                        snapshot_id,
                        now,
                        "BACKLOG",
                        deliverable_id,
                    ),
                )
                if decision == "APPROVED":
                    ledger_rows = conn.execute(
                        "SELECT credits_delta FROM ledger_entries WHERE retainer_id = ?",
                        (row["retainer_id"],),
                    ).fetchall()
                    balance = sum(float(ledger_row["credits_delta"]) for ledger_row in ledger_rows)
                    if credits > balance:
                        raise ValidationError("Insufficient retainer credits to approve this scope change.")
                    append_ledger_entry(
                        conn,
                        retainer_id=row["retainer_id"],
                        deliverable_id=deliverable_id,
                        entry_type="SCOPE_CHANGE_ADDON",
                        credits_delta=-credits,
                        note=f"Client-approved scope change: '{row['title']}'",
                        actor_id=current_user["id"],
                        snapshot_json=json.dumps(snapshot, sort_keys=True),
                    )
                conn.execute("COMMIT")
            except Exception:
                conn.execute("ROLLBACK")
                raise
            return 200, {"Content-Type": "application/json"}, {
                "message": f"Scope change {decision.lower()}.",
                "approval_snapshot_id": snapshot_id,
            }

    if method == "POST" and path.startswith("/api/deliverables/") and path.endswith("/comments"):
        deliverable_id = path.split("/")[3]
        body = parse_body(environ)
        body_text = str(body.get("body", "")).strip()
        if not body_text:
            raise ValidationError("Comment text is required.")
        with db.connect() as conn:
            row = conn.execute("SELECT * FROM deliverables WHERE id = ?", (deliverable_id,)).fetchone()
            if not row:
                raise NotFoundError("Deliverable not found.")
            retainer = conn.execute("SELECT * FROM retainers WHERE id = ?", (row["retainer_id"],)).fetchone()
            if current_user["role"] == "CLIENT" and retainer["client_org"] != current_user["organization"]:
                raise ForbiddenError("Access denied.")
            comment_id = f"cmt_{uuid.uuid4().hex[:12]}"
            conn.execute(
                "INSERT INTO deliverable_comments (id,deliverable_id,actor_id,body,created_at) VALUES (?, ?, ?, ?, ?)",
                (comment_id, deliverable_id, current_user["id"], body_text, utc_now()),
            )
            return 201, {"Content-Type": "application/json"}, {"comment_id": comment_id}

    if method == "GET" and path.startswith("/api/deliverables/") and path.endswith("/comments"):
        deliverable_id = path.split("/")[3]
        with db.connect() as conn:
            row = conn.execute("SELECT * FROM deliverables WHERE id = ?", (deliverable_id,)).fetchone()
            if not row:
                raise NotFoundError("Deliverable not found.")
            retainer = conn.execute("SELECT * FROM retainers WHERE id = ?", (row["retainer_id"],)).fetchone()
            if current_user["role"] == "CLIENT" and retainer["client_org"] != current_user["organization"]:
                raise ForbiddenError("Access denied.")
            comments = [dict(r) for r in conn.execute(
                "SELECT c.*, u.full_name, u.role FROM deliverable_comments c "
                "JOIN users u ON u.id = c.actor_id WHERE c.deliverable_id = ? ORDER BY c.created_at",
                (deliverable_id,),
            ).fetchall()]
            return 200, {"Content-Type": "application/json"}, {"comments": comments}

    if method == "POST" and path.startswith("/api/deliverables/") and path.endswith("/attachments"):
        deliverable_id = path.split("/")[3]
        body = parse_body(environ)
        file_name = str(body.get("file_name", "")).strip()
        content_type = str(body.get("content_type", "application/octet-stream")).strip()
        content = str(body.get("content_base64", "")).strip()
        if not file_name or not content:
            raise ValidationError("File name and base64 content are required.")
        try:
            base64.b64decode(content, validate=True)
        except Exception as exc:
            raise ValidationError("Attachment content must be valid base64.") from exc
        with db.connect() as conn:
            row = conn.execute("SELECT * FROM deliverables WHERE id = ?", (deliverable_id,)).fetchone()
            if not row:
                raise NotFoundError("Deliverable not found.")
            retainer = conn.execute("SELECT * FROM retainers WHERE id = ?", (row["retainer_id"],)).fetchone()
            if current_user["role"] == "CLIENT" and retainer["client_org"] != current_user["organization"]:
                raise ForbiddenError("Access denied.")
            attachment_id = f"att_{uuid.uuid4().hex[:12]}"
            conn.execute(
                "INSERT INTO deliverable_attachments "
                "(id,deliverable_id,actor_id,file_name,content_type,content_base64,created_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?)",
                (attachment_id, deliverable_id, current_user["id"], file_name, content_type, content, utc_now()),
            )
            return 201, {"Content-Type": "application/json"}, {"attachment_id": attachment_id}

    if method == "GET" and path.startswith("/api/deliverables/") and path.endswith("/attachments"):
        deliverable_id = path.split("/")[3]
        with db.connect() as conn:
            row = conn.execute("SELECT * FROM deliverables WHERE id = ?", (deliverable_id,)).fetchone()
            if not row:
                raise NotFoundError("Deliverable not found.")
            retainer = conn.execute("SELECT * FROM retainers WHERE id = ?", (row["retainer_id"],)).fetchone()
            if current_user["role"] == "CLIENT" and retainer["client_org"] != current_user["organization"]:
                raise ForbiddenError("Access denied.")
            attachments = [dict(r) for r in conn.execute(
                "SELECT id,file_name,content_type,created_at,actor_id FROM deliverable_attachments "
                "WHERE deliverable_id = ? ORDER BY created_at",
                (deliverable_id,),
            ).fetchall()]
            return 200, {"Content-Type": "application/json"}, {"attachments": attachments}

    if method == "GET" and path.startswith("/api/attachments/"):
        attachment_id = path.split("/")[3]
        with db.connect() as conn:
            attachment = conn.execute(
                "SELECT a.*, d.retainer_id FROM deliverable_attachments a "
                "JOIN deliverables d ON d.id = a.deliverable_id WHERE a.id = ?",
                (attachment_id,),
            ).fetchone()
            if not attachment:
                raise NotFoundError("Attachment not found.")
            retainer = conn.execute("SELECT * FROM retainers WHERE id = ?", (attachment["retainer_id"],)).fetchone()
            if current_user["role"] == "CLIENT" and retainer["client_org"] != current_user["organization"]:
                raise ForbiddenError("Access denied.")
            return 200, {"Content-Type": "application/json"}, {
                "file_name": attachment["file_name"],
                "content_type": attachment["content_type"],
                "content_base64": attachment["content_base64"],
            }

    if method == "POST" and path.startswith("/api/deliverables/") and path.endswith("/time"):
        deliverable_id = path.split("/")[3]
        if current_user["role"] == "CLIENT":
            raise ForbiddenError("Clients cannot log studio time.")
        body = parse_body(environ)
        try:
            minutes = int(body.get("minutes", 0))
        except (TypeError, ValueError) as exc:
            raise ValidationError("Minutes must be a whole number.") from exc
        note = str(body.get("note", "")).strip()
        if minutes <= 0:
            raise ValidationError("Minutes must be greater than zero.")
        with db.connect() as conn:
            row = conn.execute("SELECT * FROM deliverables WHERE id = ?", (deliverable_id,)).fetchone()
            if not row:
                raise NotFoundError("Deliverable not found.")
            retainer = conn.execute("SELECT * FROM retainers WHERE id = ?", (row["retainer_id"],)).fetchone()
            if current_user["role"] == "CLIENT" and retainer["client_org"] != current_user["organization"]:
                raise ForbiddenError("Access denied.")
            entry_id = f"time_{uuid.uuid4().hex[:12]}"
            conn.execute(
                "INSERT INTO time_entries (id,deliverable_id,actor_id,minutes,note,created_at) "
                "VALUES (?, ?, ?, ?, ?, ?)",
                (entry_id, deliverable_id, current_user["id"], minutes, note, utc_now()),
            )
            return 201, {"Content-Type": "application/json"}, {"time_entry_id": entry_id}

    if method == "GET" and path.startswith("/api/deliverables/") and path.endswith("/time"):
        deliverable_id = path.split("/")[3]
        with db.connect() as conn:
            row = conn.execute("SELECT * FROM deliverables WHERE id = ?", (deliverable_id,)).fetchone()
            if not row:
                raise NotFoundError("Deliverable not found.")
            retainer = conn.execute("SELECT * FROM retainers WHERE id = ?", (row["retainer_id"],)).fetchone()
            if current_user["role"] == "CLIENT" and retainer["client_org"] != current_user["organization"]:
                raise ForbiddenError("Access denied.")
            entries = [dict(r) for r in conn.execute(
                "SELECT t.*, u.full_name FROM time_entries t JOIN users u ON u.id = t.actor_id "
                "WHERE deliverable_id = ? ORDER BY created_at",
                (deliverable_id,),
            ).fetchall()]
            return 200, {"Content-Type": "application/json"}, {
                "time_entries": entries,
                "total_minutes": sum(entry["minutes"] for entry in entries),
            }

    if method == "GET" and path == "/api/notifications":
        with db.connect() as conn:
            notifications = [dict(r) for r in conn.execute(
                "SELECT * FROM notifications WHERE user_id = ? ORDER BY created_at DESC",
                (current_user["id"],),
            ).fetchall()]
            unread = sum(1 for notification in notifications if not notification["is_read"])
            return 200, {"Content-Type": "application/json"}, {
                "notifications": notifications,
                "unread_count": unread,
            }

    if method == "POST" and path.startswith("/api/notifications/") and path.endswith("/read"):
        notification_id = path.split("/")[3]
        with db.connect() as conn:
            result = conn.execute(
                "UPDATE notifications SET is_read = 1 WHERE id = ? AND user_id = ?",
                (notification_id, current_user["id"]),
            )
            if result.rowcount == 0:
                raise NotFoundError("Notification not found.")
            return 200, {"Content-Type": "application/json"}, {"message": "Notification marked as read."}

    if method == "GET" and path.startswith("/api/retainers/") and path.endswith("/dashboard"):
        retainer_id = path.split("/")[3]
        with db.connect() as conn:
            retainer = conn.execute("SELECT * FROM retainers WHERE id = ?", (retainer_id,)).fetchone()
            if not retainer:
                raise NotFoundError("Retainer not found.")
            if current_user["role"] == "CLIENT" and retainer["client_org"] != current_user["organization"]:
                raise ForbiddenError("Access denied.")
            entries = conn.execute(
                "SELECT credits_delta FROM ledger_entries WHERE retainer_id = ?",
                (retainer_id,),
            ).fetchall()
            balance = round(sum(float(entry["credits_delta"]) for entry in entries), 2)
            deliverables = [dict(r) for r in conn.execute(
                "SELECT * FROM deliverables WHERE retainer_id = ?",
                (retainer_id,),
            ).fetchall()]
            now = datetime.now(timezone.utc)
            breached = 0
            due_soon = 0
            for deliverable in deliverables:
                if deliverable["status"] == "APPROVED":
                    continue
                try:
                    due_at = datetime.fromisoformat(deliverable["sla_due_at"].replace("Z", "+00:00"))
                except (TypeError, ValueError):
                    continue
                if due_at <= now:
                    breached += 1
                elif (due_at - now).total_seconds() <= retainer["sla_response_hours"] * 3600:
                    due_soon += 1
            pending_scope = sum(1 for deliverable in deliverables if deliverable["scope_status"] == "PENDING_APPROVAL")
            minute_rows = conn.execute(
                """
                SELECT COALESCE(SUM(t.minutes), 0) AS minutes
                FROM time_entries t
                JOIN deliverables d ON d.id = t.deliverable_id
                WHERE d.retainer_id = ?
                """,
                (retainer_id,),
            ).fetchone()
            minute_total = int(minute_rows["minutes"])
            ledger_value = balance * float(retainer["hourly_rate_usd"])
            return 200, {"Content-Type": "application/json"}, {
                "credit_balance": balance,
                "credit_utilization": round(max(0.0, float(retainer["monthly_credits"]) - balance), 2),
                "dollar_value": round(ledger_value, 2),
                "deliverable_count": len(deliverables),
                "approved_count": sum(1 for deliverable in deliverables if deliverable["status"] == "APPROVED"),
                "pending_scope_count": pending_scope,
                "breached_count": breached,
                "due_soon_count": due_soon,
                "time_minutes": minute_total,
            }

    if method == "POST" and path.startswith("/api/retainers/") and path.endswith("/renew"):
        retainer_id = path.split("/")[3]
        if current_user["role"] != "ADMIN":
            raise ForbiddenError("Only Studio Admins can renew retainers.")
        body = parse_body(environ)
        rollover = body.get("rollover", True) in (True, "true", "1", 1)
        with db.connect() as conn:
            retainer = conn.execute("SELECT * FROM retainers WHERE id = ?", (retainer_id,)).fetchone()
            if not retainer:
                raise NotFoundError("Retainer not found.")
            conn.execute("BEGIN IMMEDIATE")
            try:
                open_period = conn.execute(
                    "SELECT * FROM credit_periods WHERE retainer_id = ? AND status = 'OPEN' "
                    "ORDER BY period_start DESC LIMIT 1",
                    (retainer_id,),
                ).fetchone()
                if open_period:
                    conn.execute(
                        "UPDATE credit_periods SET status = 'CLOSED', period_end = ? WHERE id = ?",
                        (utc_now(), open_period["id"]),
                    )
                now = datetime.now(timezone.utc)
                period_start = now.isoformat()
                next_month = (now.replace(day=28) + timedelta(days=4)).replace(day=1)
                period_end = (next_month - timedelta(days=1)).replace(hour=23, minute=59, second=59).isoformat()
                period_id = f"prd_{uuid.uuid4().hex[:12]}"
                rollover_credits = 0.0
                if rollover:
                    ledger_rows = conn.execute(
                        "SELECT credits_delta FROM ledger_entries WHERE retainer_id = ?",
                        (retainer_id,),
                    ).fetchall()
                    rollover_credits = max(0.0, round(sum(float(row["credits_delta"]) for row in ledger_rows), 2))
                conn.execute(
                    "INSERT INTO credit_periods "
                    "(id,retainer_id,period_start,period_end,allocated_credits,rollover_credits,status) "
                    "VALUES (?, ?, ?, ?, ?, ?, 'OPEN')",
                    (
                        period_id,
                        retainer_id,
                        period_start,
                        period_end,
                        float(retainer["monthly_credits"]),
                        rollover_credits,
                    ),
                )
                if rollover:
                    allocation = float(retainer["monthly_credits"])
                else:
                    ledger_rows = conn.execute(
                        "SELECT credits_delta FROM ledger_entries WHERE retainer_id = ?",
                        (retainer_id,),
                    ).fetchall()
                    current_balance = sum(float(row["credits_delta"]) for row in ledger_rows)
                    if current_balance > 0:
                        append_ledger_entry(
                            conn,
                            retainer_id=retainer_id,
                            deliverable_id=None,
                            entry_type="REFUND",
                            credits_delta=-current_balance,
                            note="Reset unused credits at the start of a new monthly cycle",
                            actor_id=current_user["id"],
                            period_id=period_id,
                        )
                    allocation = float(retainer["monthly_credits"])
                append_ledger_entry(
                    conn,
                    retainer_id=retainer_id,
                    deliverable_id=None,
                    entry_type="ALLOCATION",
                    credits_delta=allocation,
                    note=f"Monthly cycle allocation ({'with rollover' if rollover else 'reset'})",
                    actor_id=current_user["id"],
                    period_id=period_id,
                )
                conn.execute("COMMIT")
            except Exception:
                conn.execute("ROLLBACK")
                raise
            return 201, {"Content-Type": "application/json"}, {
                "message": "Retainer credit cycle renewed.",
                "period_id": period_id,
                "allocated_credits": allocation,
            }

    if method == "GET" and path.startswith("/api/retainers/") and path.endswith("/export"):
        retainer_id = path.split("/")[3]
        with db.connect() as conn:
            retainer = conn.execute("SELECT * FROM retainers WHERE id = ?", (retainer_id,)).fetchone()
            if not retainer:
                raise NotFoundError("Retainer not found.")
            if current_user["role"] == "CLIENT" and retainer["client_org"] != current_user["organization"]:
                raise ForbiddenError("Access denied.")
            deliverables = [dict(r) for r in conn.execute(
                "SELECT id,title,description,priority,status,estimated_credits,actual_credits,"
                "is_out_of_scope,scope_status,sla_due_at,completed_at FROM deliverables "
                "WHERE retainer_id = ?",
                (retainer_id,),
            ).fetchall()]
            ledger_entries = [dict(r) for r in conn.execute(
                "SELECT id,entry_type,credits_delta,note,prev_hash,entry_hash,created_at "
                "FROM ledger_entries WHERE retainer_id = ? ORDER BY rowid",
                (retainer_id,),
            ).fetchall()]
            output = io.StringIO()
            writer = csv.DictWriter(output, fieldnames=[
                "section", "id", "title", "type", "status", "credits_delta",
                "estimated_credits", "actual_credits", "description", "created_at", "note",
            ])
            writer.writeheader()
            for deliverable in deliverables:
                writer.writerow({
                    "section": "DELIVERABLE",
                    "id": deliverable["id"],
                    "title": deliverable["title"],
                    "status": deliverable["scope_status"] + "/" + deliverable["status"],
                    "estimated_credits": deliverable["estimated_credits"],
                    "actual_credits": deliverable["actual_credits"],
                    "description": deliverable["description"],
                    "created_at": deliverable["completed_at"] or "",
                })
            for entry in ledger_entries:
                writer.writerow({
                    "section": "LEDGER",
                    "id": entry["id"],
                    "type": entry["entry_type"],
                    "credits_delta": entry["credits_delta"],
                    "created_at": entry["created_at"],
                    "note": entry["note"],
                })
            return 200, {"Content-Type": "application/json"}, {
                "file_name": f"{retainer_id}-export.csv",
                "csv": output.getvalue(),
            }

    if method == "POST" and path == "/api/admin/team-member":
        if current_user["role"] != "ADMIN":
            raise ForbiddenError("Only Studio Admins can manage team members.")
        body = parse_body(environ)
        full_name = str(body.get("full_name", "")).strip()
        email = str(body.get("email", "")).strip().lower()
        password = str(body.get("password", "")).strip()
        role = str(body.get("role", "LEAD")).strip().upper()
        organization = str(body.get("organization", "Studio Internal")).strip()
        if role not in ("ADMIN", "LEAD"):
            raise ValidationError("Team role must be ADMIN or LEAD.")
        if len(password) < 12:
            raise ValidationError("Temporary password must be at least 12 characters.")
        if not full_name or not email:
            raise ValidationError("Name and email are required.")
        with db.connect() as conn:
            if conn.execute("SELECT id FROM users WHERE email = ?", (email,)).fetchone():
                raise ValidationError("A user with this email already exists.")
            user_id = f"usr_{uuid.uuid4().hex[:10]}"
            conn.execute(
                "INSERT INTO users (id,email,full_name,role,organization,password_hash,created_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?)",
                (user_id, email, full_name, role, organization, hash_password(password), utc_now()),
            )
            return 201, {"Content-Type": "application/json"}, {
                "message": "Team member provisioned.",
                "user_id": user_id,
            }

    if method == "GET" and path.startswith("/api/retainers/") and path.endswith("/ledger"):
        retainer_id = path.split("/")[3]
        with db.connect() as conn:
            ret = conn.execute("SELECT * FROM retainers WHERE id = ?", (retainer_id,)).fetchone()
            if not ret:
                raise NotFoundError("Retainer not found.")
            if current_user["role"] == "CLIENT" and ret["client_org"] != current_user["organization"]:
                raise ForbiddenError("Access denied.")
            
            entries = [dict(r) for r in conn.execute("SELECT * FROM ledger_entries WHERE retainer_id = ? ORDER BY rowid ASC", (retainer_id,)).fetchall()]
            verification = verify_ledger_chain(conn, retainer_id)
            balance = sum(float(e["credits_delta"]) for e in entries)

            return 200, {"Content-Type": "application/json"}, {
                "retainer_id": retainer_id,
                "credit_balance": round(balance, 2),
                "verification": verification,
                "ledger_entries": entries,
            }

    if method == "POST" and path == "/api/admin/onboard":
        if current_user["role"] != "ADMIN":
            raise ForbiddenError("Only Studio Admins can onboard new clients and retainers.")

        body = parse_body(environ)
        client_name = body.get("full_name", "").strip()
        client_email = body.get("email", "").strip().lower()
        client_password = body.get("password", "").strip()
        client_org = body.get("organization", "").strip()
        retainer_title = body.get("retainer_title", "").strip()
        monthly_credits = float(body.get("monthly_credits", 100.0))
        hourly_rate_usd = float(body.get("hourly_rate_usd", 150.0))
        sla_hours = int(body.get("sla_response_hours", 24))

        if not all([client_name, client_email, client_password, client_org, retainer_title]):
            raise ValidationError("All client and retainer fields are required.")
        if monthly_credits <= 0 or hourly_rate_usd <= 0:
            raise ValidationError("Monthly credits and hourly rate must be greater than zero.")

        user_id = f"usr_{uuid.uuid4().hex[:10]}"
        retainer_id = f"ret_{uuid.uuid4().hex[:10]}"
        now = utc_now()

        with db.connect() as conn:
            existing = conn.execute("SELECT id FROM users WHERE email = ?", (client_email,)).fetchone()
            if existing:
                raise ValidationError("A user with this email already exists.")

            conn.execute("BEGIN IMMEDIATE")
            try:
                conn.execute(
                    """
                    INSERT INTO users (id, email, full_name, role, organization, password_hash, created_at)
                    VALUES (?, ?, ?, 'CLIENT', ?, ?, ?)
                    """,
                    (user_id, client_email, client_name, client_org, hash_password(client_password), now),
                )
                conn.execute(
                    """
                    INSERT INTO retainers (id, client_org, title, monthly_credits, hourly_rate_usd, sla_response_hours, status, created_at)
                    VALUES (?, ?, ?, ?, ?, ?, 'ACTIVE', ?)
                    """,
                    (retainer_id, client_org, retainer_title, monthly_credits, hourly_rate_usd, sla_hours, now),
                )
                append_ledger_entry(
                    conn,
                    retainer_id=retainer_id,
                    deliverable_id=None,
                    entry_type="ALLOCATION",
                    credits_delta=monthly_credits,
                    note=f"Initial retainer credit allocation for {client_org}",
                    actor_id=current_user["id"],
                )
                now_dt = datetime.now(timezone.utc)
                next_month = (now_dt.replace(day=28) + timedelta(days=4)).replace(day=1)
                period_end = (next_month - timedelta(days=1)).replace(hour=23, minute=59, second=59).isoformat()
                conn.execute(
                    "INSERT INTO credit_periods "
                    "(id,retainer_id,period_start,period_end,allocated_credits,rollover_credits,status) "
                    "VALUES (?, ?, ?, ?, ?, 0, 'OPEN')",
                    (
                        f"prd_{uuid.uuid4().hex[:12]}",
                        retainer_id,
                        now,
                        period_end,
                        monthly_credits,
                    ),
                )
                conn.execute("COMMIT")
            except Exception:
                conn.execute("ROLLBACK")
                raise

            return 201, {"Content-Type": "application/json"}, {
                "message": "Client and retainer provisioned successfully.",
                "retainer_id": retainer_id,
                "user_id": user_id,
            }

    raise NotFoundError("API endpoint not found.")