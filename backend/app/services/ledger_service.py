"""Tamper-evident, append-only credit ledger.

Every entry is chained per retainer::

    entry_hash = SHA-256(canonical_json(entry fields incl. prev_hash and seq))
    entry_mac  = HMAC-SHA-256(ledger_key, entry_hash)

* ``entry_hash`` can be re-computed by anyone from an export (see
  ``backend/tools/verify_ledger.py`` and the in-browser Ledger Inspector).
* ``entry_mac`` is keyed, so someone with only database access cannot rebuild
  a consistent chain after editing history.
* Daily *checkpoints* record the head hash and are sent to client users, which
  lets them detect truncation or rollback of the tail.
* SQLite triggers (see ``db/database.py``) block UPDATE/DELETE outright.
"""
import json
import sqlite3
import uuid
from datetime import datetime, timezone
from typing import Any, Optional

from app.core.context import AppContext
from app.core.security import compute_mac, compute_sha256

GENESIS_HASH = "0" * 64
HASH_SPEC = {
    "version": 1,
    "entry_hash": "sha256(canonical)",
    "canonical": "json.dumps(fields, sort_keys=True, separators=(',', ':'), ensure_ascii=True)",
    "fields": [
        "id", "seq", "retainer_id", "deliverable_id", "entry_type", "credits_delta(%.4f string)",
        "amount_usd(%.2f string)", "note", "metadata(raw JSON string)", "actor_id", "prev_hash", "created_at",
    ],
    "genesis_prev_hash": GENESIS_HASH,
}


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _fmt_credits(value: float) -> str:
    return f"{round(float(value), 4) + 0.0:.4f}"


def _fmt_usd(value: float) -> str:
    return f"{round(float(value), 2) + 0.0:.2f}"


def canonical_payload(e: dict) -> str:
    """Deterministic serialisation of an entry (excludes hash/mac)."""
    return json.dumps(
        {
            "id": e["id"],
            "seq": int(e["seq"]),
            "retainer_id": e["retainer_id"],
            "deliverable_id": e["deliverable_id"],
            "entry_type": e["entry_type"],
            "credits_delta": _fmt_credits(e["credits_delta"]),
            "amount_usd": _fmt_usd(e["amount_usd"]),
            "note": e["note"],
            "metadata": e["metadata"],
            "actor_id": e["actor_id"],
            "prev_hash": e["prev_hash"],
            "created_at": e["created_at"],
        },
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=True,
    )


def append_ledger_entry(
    ctx: AppContext,
    conn: sqlite3.Connection,
    *,
    retainer_id: str,
    entry_type: str,
    credits_delta: float,
    note: str,
    actor_id: str,
    deliverable_id: Optional[str] = None,
    amount_usd: float = 0.0,
    metadata: Optional[dict] = None,
) -> dict:
    """Append one entry. Must be called inside ``BEGIN IMMEDIATE`` so seq/prev_hash cannot fork."""
    if not conn.in_transaction:
        raise RuntimeError("append_ledger_entry must run inside a transaction")
    last = conn.execute(
        "SELECT seq, entry_hash FROM ledger_entries WHERE retainer_id = ? ORDER BY seq DESC LIMIT 1",
        (retainer_id,),
    ).fetchone()
    seq = (last["seq"] + 1) if last else 1
    entry = {
        "id": f"led_{uuid.uuid4().hex[:12]}",
        "retainer_id": retainer_id,
        "seq": seq,
        "deliverable_id": deliverable_id,
        "entry_type": entry_type,
        "credits_delta": round(float(credits_delta), 4) + 0.0,
        "amount_usd": round(float(amount_usd), 2) + 0.0,
        "note": note,
        "metadata": json.dumps(metadata or {}, sort_keys=True, separators=(",", ":"), ensure_ascii=True),
        "actor_id": actor_id,
        "prev_hash": last["entry_hash"] if last else GENESIS_HASH,
        "created_at": utc_now(),
    }
    entry["entry_hash"] = compute_sha256(canonical_payload(entry))
    entry["entry_mac"] = compute_mac(ctx.settings.ledger_key, entry["entry_hash"])
    conn.execute(
        """INSERT INTO ledger_entries
           (id, retainer_id, seq, deliverable_id, entry_type, credits_delta, amount_usd, note, metadata,
            actor_id, prev_hash, entry_hash, entry_mac, created_at)
           VALUES (:id, :retainer_id, :seq, :deliverable_id, :entry_type, :credits_delta, :amount_usd, :note,
                   :metadata, :actor_id, :prev_hash, :entry_hash, :entry_mac, :created_at)""",
        entry,
    )
    return entry


def credit_balance(conn: sqlite3.Connection, retainer_id: str) -> float:
    row = conn.execute(
        "SELECT COALESCE(SUM(credits_delta), 0) AS b FROM ledger_entries WHERE retainer_id = ?", (retainer_id,)
    ).fetchone()
    return round(float(row["b"]), 4)


def serialize_entry(row: sqlite3.Row) -> dict:
    d = dict(row)
    d.pop("entry_mac", None)
    try:
        d["meta"] = json.loads(d.get("metadata") or "{}")
    except ValueError:
        d["meta"] = {}
    return d


def verify_ledger_chain(ctx: AppContext, conn: sqlite3.Connection, retainer_id: str) -> dict:
    rows = conn.execute(
        "SELECT * FROM ledger_entries WHERE retainer_id = ? ORDER BY seq ASC", (retainer_id,)
    ).fetchall()

    def broken(idx: int, row: sqlite3.Row, reason: str) -> dict:
        return {
            "valid": False,
            "reason": reason,
            "broken_at_index": idx,
            "broken_at_seq": row["seq"],
            "entry_id": row["id"],
            "entries_verified": idx,
        }

    expected_prev = GENESIS_HASH
    by_seq = {}
    for idx, row in enumerate(rows):
        if row["seq"] != idx + 1:
            return broken(idx, row, "SEQ_GAP")
        if row["prev_hash"] != expected_prev:
            return broken(idx, row, "PREV_HASH_MISMATCH")
        if compute_sha256(canonical_payload(dict(row))) != row["entry_hash"]:
            return broken(idx, row, "HASH_MISMATCH")
        if compute_mac(ctx.settings.ledger_key, row["entry_hash"]) != row["entry_mac"]:
            return broken(idx, row, "MAC_MISMATCH")
        expected_prev = row["entry_hash"]
        by_seq[row["seq"]] = row["entry_hash"]

    checkpoint_failures = []
    for cp in conn.execute(
        "SELECT * FROM ledger_checkpoints WHERE retainer_id = ? ORDER BY head_seq", (retainer_id,)
    ).fetchall():
        mac_ok = compute_mac(ctx.settings.ledger_key, f"{cp['retainer_id']}:{cp['head_seq']}:{cp['head_hash']}") == cp["mac"]
        if not mac_ok:
            checkpoint_failures.append({"checkpoint_id": cp["id"], "reason": "CHECKPOINT_MAC_MISMATCH"})
        elif cp["head_seq"] > len(rows):
            checkpoint_failures.append({"checkpoint_id": cp["id"], "reason": "LEDGER_TRUNCATED"})
        elif by_seq.get(cp["head_seq"]) != cp["head_hash"]:
            checkpoint_failures.append({"checkpoint_id": cp["id"], "reason": "CHECKPOINT_HASH_MISMATCH"})

    return {
        "valid": not checkpoint_failures,
        "entries_verified": len(rows),
        "head_seq": len(rows),
        "head_hash": expected_prev,
        "checkpoint_failures": checkpoint_failures,
        **({"reason": checkpoint_failures[0]["reason"]} if checkpoint_failures else {}),
    }


def create_checkpoint(ctx: AppContext, conn: sqlite3.Connection, retainer_id: str) -> Optional[dict]:
    """Record the current head hash if the chain advanced since the last checkpoint."""
    head = conn.execute(
        "SELECT seq, entry_hash FROM ledger_entries WHERE retainer_id = ? ORDER BY seq DESC LIMIT 1",
        (retainer_id,),
    ).fetchone()
    if not head:
        return None
    last = conn.execute(
        "SELECT head_seq FROM ledger_checkpoints WHERE retainer_id = ? ORDER BY head_seq DESC LIMIT 1",
        (retainer_id,),
    ).fetchone()
    if last and last["head_seq"] >= head["seq"]:
        return None
    cp = {
        "id": f"chk_{uuid.uuid4().hex[:12]}",
        "retainer_id": retainer_id,
        "head_seq": head["seq"],
        "head_hash": head["entry_hash"],
        "created_at": utc_now(),
    }
    cp["mac"] = compute_mac(ctx.settings.ledger_key, f"{retainer_id}:{cp['head_seq']}:{cp['head_hash']}")
    conn.execute(
        "INSERT INTO ledger_checkpoints (id, retainer_id, head_seq, head_hash, mac, created_at) "
        "VALUES (:id, :retainer_id, :head_seq, :head_hash, :mac, :created_at)",
        cp,
    )
    return cp
