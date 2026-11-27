import sqlite3
from contextlib import contextmanager
from pathlib import Path
from typing import Iterator

SCHEMA_SQL = """
PRAGMA journal_mode = WAL;
PRAGMA foreign_keys = ON;

CREATE TABLE IF NOT EXISTS users (
    id TEXT PRIMARY KEY,
    email TEXT UNIQUE NOT NULL,
    full_name TEXT NOT NULL,
    role TEXT NOT NULL CHECK (role IN ('ADMIN', 'LEAD', 'CLIENT')),
    organization TEXT NOT NULL,
    password_hash TEXT NOT NULL,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS retainers (
    id TEXT PRIMARY KEY,
    client_org TEXT NOT NULL,
    title TEXT NOT NULL,
    monthly_credits REAL NOT NULL CHECK (monthly_credits > 0),
    hourly_rate_usd REAL NOT NULL CHECK (hourly_rate_usd > 0),
    sla_response_hours INTEGER NOT NULL DEFAULT 24,
    status TEXT NOT NULL CHECK (status IN ('ACTIVE', 'PAUSED', 'ARCHIVED')),
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS deliverables (
    id TEXT PRIMARY KEY,
    retainer_id TEXT NOT NULL REFERENCES retainers(id) ON DELETE CASCADE,
    title TEXT NOT NULL,
    description TEXT NOT NULL,
    priority TEXT NOT NULL CHECK (priority IN ('LOW', 'MEDIUM', 'HIGH', 'CRITICAL')),
    status TEXT NOT NULL CHECK (status IN ('BACKLOG', 'IN_PROGRESS', 'IN_REVIEW', 'REVISION_REQUESTED', 'APPROVED')),
    estimated_credits REAL NOT NULL CHECK (estimated_credits >= 0),
    actual_credits REAL NOT NULL DEFAULT 0,
    is_out_of_scope INTEGER NOT NULL DEFAULT 0,
    sla_due_at TEXT NOT NULL,
    created_by TEXT NOT NULL REFERENCES users(id),
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS ledger_entries (
    id TEXT PRIMARY KEY,
    retainer_id TEXT NOT NULL REFERENCES retainers(id) ON DELETE CASCADE,
    deliverable_id TEXT REFERENCES deliverables(id) ON DELETE SET NULL,
    entry_type TEXT NOT NULL CHECK (entry_type IN ('ALLOCATION', 'DEBIT', 'SCOPE_CHANGE_ADDON', 'REFUND')),
    credits_delta REAL NOT NULL,
    note TEXT NOT NULL,
    actor_id TEXT NOT NULL REFERENCES users(id),
    prev_hash TEXT NOT NULL,
    entry_hash TEXT NOT NULL,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS approval_snapshots (
    id TEXT PRIMARY KEY,
    deliverable_id TEXT NOT NULL REFERENCES deliverables(id) ON DELETE CASCADE,
    retainer_id TEXT NOT NULL REFERENCES retainers(id) ON DELETE CASCADE,
    title TEXT NOT NULL,
    description TEXT NOT NULL,
    priority TEXT NOT NULL,
    credits REAL NOT NULL,
    hourly_rate_usd REAL NOT NULL,
    snapshot_hash TEXT NOT NULL,
    approved_by TEXT NOT NULL REFERENCES users(id),
    approved_at TEXT NOT NULL,
    decision TEXT NOT NULL CHECK (decision IN ('APPROVED', 'REJECTED'))
);

CREATE TABLE IF NOT EXISTS deliverable_comments (
    id TEXT PRIMARY KEY,
    deliverable_id TEXT NOT NULL REFERENCES deliverables(id) ON DELETE CASCADE,
    actor_id TEXT NOT NULL REFERENCES users(id),
    body TEXT NOT NULL,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS deliverable_attachments (
    id TEXT PRIMARY KEY,
    deliverable_id TEXT NOT NULL REFERENCES deliverables(id) ON DELETE CASCADE,
    actor_id TEXT NOT NULL REFERENCES users(id),
    file_name TEXT NOT NULL,
    content_type TEXT NOT NULL,
    content_base64 TEXT NOT NULL,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS time_entries (
    id TEXT PRIMARY KEY,
    deliverable_id TEXT NOT NULL REFERENCES deliverables(id) ON DELETE CASCADE,
    actor_id TEXT NOT NULL REFERENCES users(id),
    minutes INTEGER NOT NULL CHECK (minutes > 0),
    note TEXT NOT NULL,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS credit_periods (
    id TEXT PRIMARY KEY,
    retainer_id TEXT NOT NULL REFERENCES retainers(id) ON DELETE CASCADE,
    period_start TEXT NOT NULL,
    period_end TEXT NOT NULL,
    allocated_credits REAL NOT NULL,
    rollover_credits REAL NOT NULL DEFAULT 0,
    status TEXT NOT NULL CHECK (status IN ('OPEN', 'CLOSED'))
);

CREATE TABLE IF NOT EXISTS sla_events (
    id TEXT PRIMARY KEY,
    deliverable_id TEXT NOT NULL REFERENCES deliverables(id) ON DELETE CASCADE,
    retainer_id TEXT NOT NULL REFERENCES retainers(id) ON DELETE CASCADE,
    event_type TEXT NOT NULL CHECK (event_type IN ('DUE_SOON', 'BREACHED', 'COMPLETED')),
    due_at TEXT NOT NULL,
    recorded_at TEXT NOT NULL,
    actor_id TEXT
);

CREATE TABLE IF NOT EXISTS notifications (
    id TEXT PRIMARY KEY,
    user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    title TEXT NOT NULL,
    message TEXT NOT NULL,
    type TEXT NOT NULL,
    is_read INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL
);
"""


class Database:
    def __init__(self, db_path: Path) -> None:
        self.db_path = db_path
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._init_schema()

    @contextmanager
    def connect(self) -> Iterator[sqlite3.Connection]:
        conn = sqlite3.connect(str(self.db_path), isolation_level=None)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys = ON;")
        try:
            yield conn
        finally:
            conn.close()

    def _init_schema(self) -> None:
        with self.connect() as conn:
            conn.executescript(SCHEMA_SQL)
            deliverable_columns = {
                "scope_status": "TEXT NOT NULL DEFAULT 'APPROVED'",
                "scope_requested_at": "TEXT",
                "approval_snapshot_id": "TEXT",
                "review_started_at": "TEXT",
                "completed_at": "TEXT",
            }
            existing_deliverable_columns = {
                row["name"] for row in conn.execute("PRAGMA table_info(deliverables)").fetchall()
            }
            for name, definition in deliverable_columns.items():
                if name not in existing_deliverable_columns:
                    conn.execute(f"ALTER TABLE deliverables ADD COLUMN {name} {definition}")

            ledger_columns = {
                "snapshot_json": "TEXT",
                "period_id": "TEXT",
            }
            existing_ledger_columns = {
                row["name"] for row in conn.execute("PRAGMA table_info(ledger_entries)").fetchall()
            }
            for name, definition in ledger_columns.items():
                if name not in existing_ledger_columns:
                    conn.execute(f"ALTER TABLE ledger_entries ADD COLUMN {name} {definition}")