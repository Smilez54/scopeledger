"""Authentication, password lifecycle, invitations, users and organizations."""
import uuid
from datetime import datetime, timedelta, timezone
from typing import Optional

from app.core.context import AppContext
from app.core.errors import ConflictError, ForbiddenError, NotFoundError, UnauthorizedError, ValidationError
from app.core.security import (
    DUMMY_HASH, create_access_token, hash_password, hash_token, new_one_time_token,
    password_needs_rehash, validate_password_strength, verify_password,
)
from app.services.ledger_service import utc_now
from app.services.notification_service import audit, queue_email

RESET_TTL = timedelta(minutes=30)
INVITE_TTL = timedelta(days=7)
LOGIN_PER_EMAIL = (5, 900)
LOGIN_PER_IP = (30, 900)


def public_user(row) -> dict:
    return {
        "id": row["id"], "email": row["email"], "full_name": row["full_name"], "role": row["role"],
        "org_id": row["org_id"], "organization": row["org_name"] if "org_name" in row.keys() else None,
        "is_active": bool(row["is_active"]),
    }


def load_user(conn, user_id: str):
    return conn.execute(
        "SELECT u.*, o.name AS org_name FROM users u LEFT JOIN organizations o ON o.id = u.org_id WHERE u.id = ?",
        (user_id,),
    ).fetchone()


def login(ctx: AppContext, email: str, password: str, ip: str) -> tuple:
    ctx.limiter.check(f"login-ip:{ip}", *LOGIN_PER_IP)
    ctx.limiter.check(f"login-email:{email}", *LOGIN_PER_EMAIL)
    with ctx.db.connect() as conn:
        row = conn.execute(
            "SELECT u.*, o.name AS org_name FROM users u LEFT JOIN organizations o ON o.id = u.org_id WHERE u.email = ?",
            (email,),
        ).fetchone()
        ok = verify_password(password, row["password_hash"] if row else DUMMY_HASH)  # constant-ish time
        if not row or not ok or not row["is_active"]:
            audit(conn, row["id"] if row else None, "auth.login_failed", email, ip)
            raise UnauthorizedError("Invalid email or password.")
        ctx.limiter.reset(f"login-email:{email}")
        if password_needs_rehash(row["password_hash"]):
            conn.execute("UPDATE users SET password_hash = ? WHERE id = ?", (hash_password(password), row["id"]))
        conn.execute("UPDATE users SET last_login_at = ? WHERE id = ?", (utc_now(), row["id"]))
        audit(conn, row["id"], "auth.login", email, ip)
        token = create_access_token(
            {"sub": row["id"], "role": row["role"], "ver": row["token_version"]},
            ctx.settings.secret_key, ctx.settings.token_ttl_seconds,
        )
        return token, public_user(row)


def authenticate_token_claims(ctx: AppContext, claims: dict) -> dict:
    uid = claims.get("sub")
    if not uid:
        raise UnauthorizedError("Invalid token claims.")
    with ctx.db.connect() as conn:
        row = load_user(conn, uid)
    if not row or not row["is_active"]:
        raise UnauthorizedError("Account is no longer active.")
    if int(claims.get("ver", 0)) != row["token_version"]:
        raise UnauthorizedError("Session was revoked. Please sign in again.")
    return public_user(row)


def logout_everywhere(ctx: AppContext, user: dict, ip: str) -> None:
    with ctx.db.transaction() as conn:
        conn.execute("UPDATE users SET token_version = token_version + 1 WHERE id = ?", (user["id"],))
        audit(conn, user["id"], "auth.logout_all", user["email"], ip)


def change_password(ctx: AppContext, user: dict, current: str, new: str, ip: str) -> None:
    validate_password_strength(new)
    with ctx.db.transaction() as conn:
        row = conn.execute("SELECT password_hash FROM users WHERE id = ?", (user["id"],)).fetchone()
        if not verify_password(current, row["password_hash"]):
            raise ValidationError("Current password is incorrect.", {"field": "current_password"})
        conn.execute("UPDATE users SET password_hash = ?, token_version = token_version + 1 WHERE id = ?",
                     (hash_password(new), user["id"]))
        audit(conn, user["id"], "auth.password_changed", user["email"], ip)


def request_password_reset(ctx: AppContext, email: str, ip: str) -> None:
    """Always succeeds from the caller's perspective so accounts cannot be enumerated."""
    ctx.limiter.check(f"reset-ip:{ip}", 10, 3600)
    ctx.limiter.check(f"reset-email:{email}", 3, 3600)
    with ctx.db.transaction() as conn:
        user = conn.execute("SELECT id, full_name FROM users WHERE email = ? AND is_active = 1", (email,)).fetchone()
        audit(conn, user["id"] if user else None, "auth.reset_requested", email, ip)
        if not user:
            return
        token, token_hash = new_one_time_token()
        conn.execute("INSERT INTO password_resets (token_hash, user_id, expires_at, created_at) VALUES (?, ?, ?, ?)",
                     (token_hash, user["id"], (datetime.now(timezone.utc) + RESET_TTL).isoformat(), utc_now()))
        queue_email(conn, email, "[ScopeLedger] Reset your password",
                    f"Hi {user['full_name']},\n\nUse this link within 30 minutes to choose a new password:\n"
                    f"{ctx.settings.public_url}/#/reset?token={token}\n\nIf you did not request this, ignore this email.")


def complete_password_reset(ctx: AppContext, token: str, new_password: str, ip: str) -> None:
    validate_password_strength(new_password)
    with ctx.db.transaction() as conn:
        row = conn.execute("SELECT * FROM password_resets WHERE token_hash = ?", (hash_token(token),)).fetchone()
        if (not row or row["used_at"] or datetime.fromisoformat(row["expires_at"]) < datetime.now(timezone.utc)):
            raise ValidationError("This reset link is invalid or has expired.", {"field": "token"})
        conn.execute("UPDATE password_resets SET used_at = ? WHERE token_hash = ?", (utc_now(), row["token_hash"]))
        conn.execute("UPDATE users SET password_hash = ?, token_version = token_version + 1 WHERE id = ?",
                     (hash_password(new_password), row["user_id"]))
        audit(conn, row["user_id"], "auth.password_reset", "", ip)


# --------------------------------------------------------------------------- #
# Invitations
# --------------------------------------------------------------------------- #
def create_invite(ctx: AppContext, conn, *, inviter_id: str, email: str, full_name: str, role: str,
                  org_id: Optional[str]) -> str:
    """Create an invite inside the caller's transaction; returns the accept URL."""
    if conn.execute("SELECT 1 FROM users WHERE email = ?", (email,)).fetchone():
        raise ConflictError("A user with this email already exists.")
    if role == "CLIENT" and not org_id:
        raise ValidationError("Client users must belong to an organization.", {"field": "org_id"})
    conn.execute("DELETE FROM invites WHERE email = ? AND used_at IS NULL", (email,))
    token, token_hash = new_one_time_token()
    conn.execute(
        "INSERT INTO invites (token_hash, email, full_name, role, org_id, invited_by, expires_at, created_at) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
        (token_hash, email, full_name, role, org_id, inviter_id,
         (datetime.now(timezone.utc) + INVITE_TTL).isoformat(), utc_now()),
    )
    url = f"{ctx.settings.public_url}/#/invite?token={token}"
    queue_email(conn, email, "[ScopeLedger] You have been invited",
                f"Hi {full_name},\n\nYou were invited to ScopeLedger as {role}.\nSet your password here (valid 7 days):\n{url}")
    return url


def _live_invite(conn, token: str):
    row = conn.execute("SELECT * FROM invites WHERE token_hash = ?", (hash_token(token),)).fetchone()
    if not row or row["used_at"] or datetime.fromisoformat(row["expires_at"]) < datetime.now(timezone.utc):
        raise ValidationError("This invitation is invalid or has expired.", {"field": "token"})
    return row


def inspect_invite(ctx: AppContext, token: str) -> dict:
    with ctx.db.connect() as conn:
        row = _live_invite(conn, token)
        org = conn.execute("SELECT name FROM organizations WHERE id = ?", (row["org_id"],)).fetchone() if row["org_id"] else None
        return {"email": row["email"], "full_name": row["full_name"], "role": row["role"],
                "organization": org["name"] if org else None}


def accept_invite(ctx: AppContext, token: str, password: str, ip: str) -> dict:
    validate_password_strength(password)
    with ctx.db.transaction() as conn:
        inv = _live_invite(conn, token)
        if conn.execute("SELECT 1 FROM users WHERE email = ?", (inv["email"],)).fetchone():
            raise ConflictError("A user with this email already exists.")
        uid = f"usr_{uuid.uuid4().hex[:10]}"
        conn.execute(
            "INSERT INTO users (id, email, full_name, role, org_id, password_hash, created_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
            (uid, inv["email"], inv["full_name"], inv["role"], inv["org_id"], hash_password(password), utc_now()),
        )
        conn.execute("UPDATE invites SET used_at = ? WHERE token_hash = ?", (utc_now(), inv["token_hash"]))
        audit(conn, uid, "auth.invite_accepted", inv["email"], ip)
        return public_user(load_user(conn, uid))


# --------------------------------------------------------------------------- #
# Admin: users & organizations
# --------------------------------------------------------------------------- #
def list_users(ctx: AppContext) -> list:
    with ctx.db.connect() as conn:
        rows = conn.execute(
            "SELECT u.*, o.name AS org_name FROM users u LEFT JOIN organizations o ON o.id = u.org_id "
            "WHERE u.id != 'usr_system' ORDER BY u.role, u.full_name").fetchall()
        pending = conn.execute(
            "SELECT i.email, i.full_name, i.role, i.expires_at, o.name AS org_name FROM invites i "
            "LEFT JOIN organizations o ON o.id = i.org_id WHERE i.used_at IS NULL AND i.expires_at > ?",
            (datetime.now(timezone.utc).isoformat(),)).fetchall()
    return [
        {**public_user(r), "last_login_at": r["last_login_at"], "created_at": r["created_at"]} for r in rows
    ] + [{"id": None, "email": p["email"], "full_name": p["full_name"], "role": p["role"], "organization": p["org_name"],
          "is_active": False, "invited": True, "expires_at": p["expires_at"]} for p in pending]


def update_user(ctx: AppContext, actor: dict, user_id: str, *, is_active: Optional[bool], role: Optional[str],
                ip: str) -> dict:
    if user_id == actor["id"]:
        raise ConflictError("You cannot change your own role or deactivate yourself.")
    with ctx.db.transaction() as conn:
        target = load_user(conn, user_id)
        if not target or user_id == "usr_system":
            raise NotFoundError("User not found.")
        if role and role != target["role"]:
            if target["role"] == "CLIENT" or role == "CLIENT":
                raise ValidationError("Role cannot be changed to or from CLIENT.", {"field": "role"})
            conn.execute("UPDATE users SET role = ?, token_version = token_version + 1 WHERE id = ?", (role, user_id))
        if is_active is not None:
            conn.execute("UPDATE users SET is_active = ?, token_version = token_version + 1 WHERE id = ?",
                         (int(is_active), user_id))
        audit(conn, actor["id"], "admin.user_updated", user_id, ip, {"is_active": is_active, "role": role})
        return public_user(load_user(conn, user_id))


def ensure_organization(conn, name: str) -> str:
    row = conn.execute("SELECT id FROM organizations WHERE name = ?", (name,)).fetchone()
    if row:
        return row["id"]
    oid = f"org_{uuid.uuid4().hex[:10]}"
    conn.execute("INSERT INTO organizations (id, name, created_at) VALUES (?, ?, ?)", (oid, name, utc_now()))
    return oid
