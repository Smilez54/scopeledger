import json
import math
import sqlite3
import uuid
from datetime import datetime, timezone
from typing import Any, Optional

from app.core.errors import ConflictError, ForbiddenError, NotFoundError, ValidationError
from app.core.security import compute_sha256

ALLOWED_TRANSITIONS: dict[str, set[str]] = {
    "BACKLOG": {"IN_PROGRESS"},
    "IN_PROGRESS": {"IN_REVIEW", "BACKLOG"},
    "IN_REVIEW": {"APPROVED", "REVISION_REQUESTED"},
    "REVISION_REQUESTED": {"IN_PROGRESS", "IN_REVIEW"},
    "APPROVED": set(),
}


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def append_ledger_entry(
    conn: sqlite3.Connection,
    *,
    retainer_id: str,
    deliverable_id: Optional[str],
    entry_type: str,
    credits_delta: float,
    note: str,
    actor_id: str,
    snapshot_json: Optional[str] = None,
    period_id: Optional[str] = None,
) -> dict[str, Any]:
    last_row = conn.execute(
        "SELECT entry_hash FROM ledger_entries WHERE retainer_id = ? ORDER BY rowid DESC LIMIT 1",
        (retainer_id,),
    ).fetchone()
    prev_hash = last_row["entry_hash"] if last_row else "0" * 64
    entry_id = f"led_{uuid.uuid4().hex[:12]}"
    created_at = utc_now()

    canonical = json.dumps(
        {
            "id": entry_id,
            "retainer_id": retainer_id,
            "deliverable_id": deliverable_id,
            "entry_type": entry_type,
            "credits_delta": round(credits_delta, 4),
            "note": note,
            "actor_id": actor_id,
            "prev_hash": prev_hash,
            "created_at": created_at,
            "snapshot_json": snapshot_json,
            "period_id": period_id,
        },
        sort_keys=True,
    )
    entry_hash = compute_sha256(canonical)

    conn.execute(
        """
        INSERT INTO ledger_entries
        (id, retainer_id, deliverable_id, entry_type, credits_delta, note, actor_id, prev_hash, entry_hash, created_at, snapshot_json, period_id)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            entry_id,
            retainer_id,
            deliverable_id,
            entry_type,
            round(credits_delta, 4),
            note,
            actor_id,
            prev_hash,
            entry_hash,
            created_at,
            snapshot_json,
            period_id,
        ),
    )
    return {
        "id": entry_id,
        "retainer_id": retainer_id,
        "deliverable_id": deliverable_id,
        "entry_type": entry_type,
        "credits_delta": round(credits_delta, 4),
        "note": note,
        "actor_id": actor_id,
        "prev_hash": prev_hash,
        "entry_hash": entry_hash,
        "created_at": created_at,
        "snapshot_json": snapshot_json,
        "period_id": period_id,
    }


def verify_ledger_chain(conn: sqlite3.Connection, retainer_id: str) -> dict[str, Any]:
    rows = conn.execute(
        "SELECT * FROM ledger_entries WHERE retainer_id = ? ORDER BY rowid ASC",
        (retainer_id,),
    ).fetchall()

    expected_prev = "0" * 64
    for idx, row in enumerate(rows):
        if row["prev_hash"] != expected_prev:
            return {"valid": False, "broken_at_index": idx, "entry_id": row["id"]}
        canonical = json.dumps(
            {
                "id": row["id"],
                "retainer_id": row["retainer_id"],
                "deliverable_id": row["deliverable_id"],
                "entry_type": row["entry_type"],
                "credits_delta": round(float(row["credits_delta"]), 4),
                "note": row["note"],
                "actor_id": row["actor_id"],
                "prev_hash": row["prev_hash"],
                "created_at": row["created_at"],
                "snapshot_json": row["snapshot_json"] if "snapshot_json" in row.keys() else None,
                "period_id": row["period_id"] if "period_id" in row.keys() else None,
            },
            sort_keys=True,
        )
        if compute_sha256(canonical) != row["entry_hash"]:
            return {"valid": False, "broken_at_index": idx, "entry_id": row["id"]}
        expected_prev = row["entry_hash"]

    return {"valid": True, "entries_verified": len(rows), "head_hash": expected_prev}


def transition_deliverable(
    conn: sqlite3.Connection,
    *,
    deliverable_id: str,
    next_status: str,
    actor: dict[str, Any],
    actual_credits: Optional[float] = None,
) -> dict[str, Any]:
    row = conn.execute("SELECT * FROM deliverables WHERE id = ?", (deliverable_id,)).fetchone()
    if not row:
        raise NotFoundError("Deliverable not found.")

    retainer = conn.execute("SELECT * FROM retainers WHERE id = ?", (row["retainer_id"],)).fetchone()
    if not retainer:
        raise NotFoundError("Retainer not found.")
    if actor["role"] == "CLIENT" and retainer["client_org"] != actor["organization"]:
        raise ForbiddenError("Access denied to this retainer.")
    if actor["role"] not in ("ADMIN", "LEAD", "CLIENT"):
        raise ForbiddenError("This role cannot transition deliverables.")
    if row["is_out_of_scope"] == 1 and row["scope_status"] != "APPROVED":
        raise ConflictError("Out-of-scope work must be approved by the client before work can begin.")
    if row["scope_status"] == "REJECTED":
        raise ConflictError("This scope change was rejected by the client.")

    current_status = row["status"]
    if next_status not in ALLOWED_TRANSITIONS.get(current_status, set()):
        raise ConflictError(f"Invalid transition from {current_status} to {next_status}.")

    if next_status == "APPROVED" and actor["role"] not in ("CLIENT", "ADMIN"):
        raise ForbiddenError("Only a Client or Studio Admin can sign off on deliverables.")

    if next_status == "IN_REVIEW" and actor["role"] == "CLIENT":
        raise ForbiddenError("Clients cannot submit deliverables for review.")

    credits_to_burn = float(actual_credits) if actual_credits is not None else float(row["estimated_credits"])
    if credits_to_burn < 0 or not math.isfinite(credits_to_burn):
        raise ValidationError("Credits cannot be negative.")

    if next_status == "APPROVED":
        ledger_rows = conn.execute(
            "SELECT credits_delta FROM ledger_entries WHERE retainer_id = ?",
            (row["retainer_id"],),
        ).fetchall()
        balance = sum(float(ledger_row["credits_delta"]) for ledger_row in ledger_rows)
        if row["is_out_of_scope"] == 0 and credits_to_burn > balance:
            raise ValidationError("Insufficient retainer credits to approve this deliverable.")

    now = utc_now()
    conn.execute("BEGIN IMMEDIATE")
    try:
        conn.execute(
            "UPDATE deliverables SET status = ?, actual_credits = ?, updated_at = ? WHERE id = ?",
            (next_status, credits_to_burn, now, deliverable_id),
        )
        if next_status == "APPROVED":
            snapshot_id = f"aps_{uuid.uuid4().hex[:12]}"
            snapshot = {
                "deliverable_id": deliverable_id,
                "retainer_id": row["retainer_id"],
                "title": row["title"],
                "description": row["description"],
                "priority": row["priority"],
                "credits": round(credits_to_burn, 4),
                "hourly_rate_usd": float(retainer["hourly_rate_usd"]),
                "approved_by": actor["id"],
                "approved_at": now,
            }
            snapshot_hash = compute_sha256(json.dumps(snapshot, sort_keys=True))
            conn.execute(
                """
                INSERT INTO approval_snapshots
                (id, deliverable_id, retainer_id, title, description, priority, credits, hourly_rate_usd,
                 snapshot_hash, approved_by, approved_at, decision)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'APPROVED')
                """,
                (
                    snapshot_id,
                    deliverable_id,
                    row["retainer_id"],
                    row["title"],
                    row["description"],
                    row["priority"],
                    credits_to_burn,
                    float(retainer["hourly_rate_usd"]),
                    snapshot_hash,
                    actor["id"],
                    now,
                ),
            )
            conn.execute(
                "UPDATE deliverables SET approval_snapshot_id = ?, completed_at = ? WHERE id = ?",
                (snapshot_id, now, deliverable_id),
            )

        if next_status == "APPROVED" and credits_to_burn > 0 and row["is_out_of_scope"] == 0:
            append_ledger_entry(
                conn,
                retainer_id=row["retainer_id"],
                deliverable_id=deliverable_id,
                entry_type="DEBIT",
                credits_delta=-credits_to_burn,
                note=f"Client sign-off debit for '{row['title']}'",
                actor_id=actor["id"],
                snapshot_json=json.dumps(snapshot, sort_keys=True),
            )
        conn.execute("COMMIT")
    except Exception:
        conn.execute("ROLLBACK")
        raise

    updated = conn.execute("SELECT * FROM deliverables WHERE id = ?", (deliverable_id,)).fetchone()
    return dict(updated)