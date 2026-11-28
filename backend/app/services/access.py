"""Tenant-isolation helpers. Every data route loads records through these."""
import sqlite3

from app.core.errors import ForbiddenError, NotFoundError

STAFF_ROLES = ("ADMIN", "LEAD")


def is_staff(user: dict) -> bool:
    return user["role"] in STAFF_ROLES


def require_roles(user: dict, *roles: str) -> None:
    if user["role"] not in roles:
        raise ForbiddenError()


def load_retainer(conn: sqlite3.Connection, user: dict, retainer_id: str) -> sqlite3.Row:
    row = conn.execute(
        "SELECT r.*, o.name AS org_name FROM retainers r JOIN organizations o ON o.id = r.org_id WHERE r.id = ?",
        (retainer_id,),
    ).fetchone()
    # Clients get 404 (not 403) for other tenants so IDs cannot be probed.
    if not row or (user["role"] == "CLIENT" and row["org_id"] != user["org_id"]):
        raise NotFoundError("Retainer not found.")
    return row


def load_deliverable(conn: sqlite3.Connection, user: dict, deliverable_id: str):
    row = conn.execute("SELECT * FROM deliverables WHERE id = ?", (deliverable_id,)).fetchone()
    if not row:
        raise NotFoundError("Deliverable not found.")
    retainer = load_retainer(conn, user, row["retainer_id"])
    return row, retainer


def load_scope_request(conn: sqlite3.Connection, user: dict, request_id: str):
    row = conn.execute("SELECT * FROM scope_requests WHERE id = ?", (request_id,)).fetchone()
    if not row:
        raise NotFoundError("Scope request not found.")
    retainer = load_retainer(conn, user, row["retainer_id"])
    return row, retainer
