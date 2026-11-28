"""In-app notifications, e-mail outbox and the audit trail.

Notifications and outbox rows are written inside the caller's transaction, so
they only exist if the business action committed. ``flush_outbox`` then does
the actual SMTP delivery after commit (or logs the message when no SMTP host
is configured, which is the development default).
"""
import json
import logging
import smtplib
import sqlite3
import uuid
from email.message import EmailMessage
from typing import Iterable, Optional

from app.core.context import AppContext
from app.services.ledger_service import utc_now

log = logging.getLogger("scopeledger")


def audit(conn: sqlite3.Connection, actor_id: Optional[str], action: str, target: str = "",
          ip: str = "", details: Optional[dict] = None) -> None:
    conn.execute(
        "INSERT INTO audit_events (id, actor_id, action, target, ip, details, created_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
        (f"aud_{uuid.uuid4().hex[:12]}", actor_id, action, target, ip, json.dumps(details or {}, sort_keys=True), utc_now()),
    )


def queue_email(conn: sqlite3.Connection, to_email: str, subject: str, body: str) -> None:
    conn.execute(
        "INSERT INTO email_outbox (id, to_email, subject, body, status, created_at) VALUES (?, ?, ?, ?, 'PENDING', ?)",
        (f"eml_{uuid.uuid4().hex[:12]}", to_email, subject, body, utc_now()),
    )


def staff_ids(conn: sqlite3.Connection, *, admins_only: bool = False) -> list:
    sql = "SELECT id FROM users WHERE is_active = 1 AND role IN ({})".format("'ADMIN'" if admins_only else "'ADMIN','LEAD'")
    return [r["id"] for r in conn.execute(sql).fetchall()]


def client_ids(conn: sqlite3.Connection, org_id: str) -> list:
    return [r["id"] for r in conn.execute(
        "SELECT id FROM users WHERE is_active = 1 AND role = 'CLIENT' AND org_id = ?", (org_id,)).fetchall()]


def notify(conn: sqlite3.Connection, user_ids: Iterable[str], kind: str, title: str, body: str,
           link: str = "", *, email: bool = False, exclude: Optional[str] = None) -> None:
    seen = set()
    for uid in user_ids:
        if not uid or uid in seen or uid == exclude:
            continue
        seen.add(uid)
        conn.execute(
            "INSERT INTO notifications (id, user_id, kind, title, body, link, created_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
            (f"ntf_{uuid.uuid4().hex[:12]}", uid, kind, title, body, link, utc_now()),
        )
        if email:
            row = conn.execute("SELECT email FROM users WHERE id = ?", (uid,)).fetchone()
            if row:
                queue_email(conn, row["email"], f"[ScopeLedger] {title}", f"{body}\n\n— ScopeLedger")


def flush_outbox(ctx: AppContext) -> int:
    """Deliver pending e-mails. Never raises; failures are recorded on the row."""
    sent = 0
    try:
        with ctx.db.connect() as conn:
            pending = conn.execute(
                "SELECT * FROM email_outbox WHERE status = 'PENDING' ORDER BY created_at LIMIT 50"
            ).fetchall()
            for row in pending:
                status, error = "LOGGED", None
                if ctx.settings.smtp_host:
                    try:
                        msg = EmailMessage()
                        msg["From"], msg["To"], msg["Subject"] = ctx.settings.smtp_from, row["to_email"], row["subject"]
                        msg.set_content(row["body"])
                        with smtplib.SMTP(ctx.settings.smtp_host, ctx.settings.smtp_port, timeout=8) as smtp:
                            smtp.starttls()
                            if ctx.settings.smtp_user:
                                smtp.login(ctx.settings.smtp_user, ctx.settings.smtp_password or "")
                            smtp.send_message(msg)
                        status = "SENT"
                    except Exception as exc:  # noqa: BLE001 - recorded, not raised
                        status, error = "FAILED", str(exc)[:300]
                        log.warning("email to %s failed: %s", row["to_email"], error)
                else:
                    log.info("EMAIL (no SMTP configured) to=%s subject=%s\n%s", row["to_email"], row["subject"], row["body"])
                conn.execute("UPDATE email_outbox SET status = ?, error = ? WHERE id = ?", (status, error, row["id"]))
                sent += status == "SENT"
    except Exception:  # noqa: BLE001
        log.exception("outbox flush failed")
    return sent
