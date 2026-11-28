"""SQLite access layer: WAL mode, enforced foreign keys, versioned migrations.

The ledger, audit log, checkpoints and sign-off snapshots are protected by
triggers that abort any UPDATE or DELETE, making them append-only at the
database level as well as in application code.
"""
import sqlite3
from contextlib import contextmanager
from pathlib import Path
from typing import Iterator

ENTRY_TYPES = (
    "ALLOCATION", "ROLLOVER", "EXPIRY", "DEBIT", "SCOPE_CHANGE_ADDON", "REFUND",
    "ADJUSTMENT", "OVERAGE", "SIGN_OFF", "SCOPE_REQUEST", "SCOPE_DECISION", "SLA_BREACH",
)
_ENTRY_TYPES_SQL = ", ".join(f"'{t}'" for t in ENTRY_TYPES)


def _append_only(table: str) -> str:
    return f"""
    CREATE TRIGGER IF NOT EXISTS {table}_no_update BEFORE UPDATE ON {table}
    BEGIN SELECT RAISE(ABORT, '{table} is append-only'); END;
    CREATE TRIGGER IF NOT EXISTS {table}_no_delete BEFORE DELETE ON {table}
    BEGIN SELECT RAISE(ABORT, '{table} is append-only'); END;
    """


MIGRATION_1 = f"""
CREATE TABLE organizations (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL UNIQUE COLLATE NOCASE,
    created_at TEXT NOT NULL
);

CREATE TABLE users (
    id TEXT PRIMARY KEY,
    email TEXT NOT NULL UNIQUE,
    full_name TEXT NOT NULL,
    role TEXT NOT NULL CHECK (role IN ('ADMIN', 'LEAD', 'CLIENT')),
    org_id TEXT REFERENCES organizations(id),
    password_hash TEXT NOT NULL,
    is_active INTEGER NOT NULL DEFAULT 1,
    token_version INTEGER NOT NULL DEFAULT 1,
    created_at TEXT NOT NULL,
    last_login_at TEXT,
    CHECK ((role = 'CLIENT' AND org_id IS NOT NULL) OR role != 'CLIENT')
);

CREATE TABLE retainers (
    id TEXT PRIMARY KEY,
    org_id TEXT NOT NULL REFERENCES organizations(id),
    title TEXT NOT NULL,
    monthly_credits REAL NOT NULL CHECK (monthly_credits > 0),
    hourly_rate_usd REAL NOT NULL CHECK (hourly_rate_usd > 0),
    credits_per_hour REAL NOT NULL DEFAULT 1.0 CHECK (credits_per_hour > 0),
    sla_response_hours INTEGER NOT NULL DEFAULT 24 CHECK (sla_response_hours > 0),
    overage_policy TEXT NOT NULL DEFAULT 'HARD_CAP' CHECK (overage_policy IN ('HARD_CAP', 'WARN', 'BILL')),
    rollover_policy TEXT NOT NULL DEFAULT 'NONE' CHECK (rollover_policy IN ('NONE', 'ROLLOVER')),
    rollover_cap REAL NOT NULL DEFAULT 0 CHECK (rollover_cap >= 0),
    status TEXT NOT NULL CHECK (status IN ('ACTIVE', 'PAUSED', 'ARCHIVED')),
    low_credit_alerted INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL
);

CREATE TABLE retainer_periods (
    id TEXT PRIMARY KEY,
    retainer_id TEXT NOT NULL REFERENCES retainers(id),
    seq INTEGER NOT NULL,
    period_start TEXT NOT NULL,
    period_end TEXT NOT NULL,
    closed_at TEXT,
    UNIQUE (retainer_id, seq)
);

CREATE TABLE scope_requests (
    id TEXT PRIMARY KEY,
    retainer_id TEXT NOT NULL REFERENCES retainers(id),
    title TEXT NOT NULL,
    description TEXT NOT NULL,
    priority TEXT NOT NULL CHECK (priority IN ('LOW', 'MEDIUM', 'HIGH', 'CRITICAL')),
    estimated_credits REAL CHECK (estimated_credits IS NULL OR estimated_credits > 0),
    sla_due_at TEXT,
    status TEXT NOT NULL CHECK (status IN ('REQUESTED', 'PENDING', 'APPROVED', 'REJECTED', 'CANCELLED')),
    requested_by TEXT NOT NULL REFERENCES users(id),
    quoted_by TEXT REFERENCES users(id),
    decided_by TEXT REFERENCES users(id),
    decision_note TEXT,
    deliverable_id TEXT,
    created_at TEXT NOT NULL,
    quoted_at TEXT,
    decided_at TEXT
);

CREATE TABLE deliverables (
    id TEXT PRIMARY KEY,
    retainer_id TEXT NOT NULL REFERENCES retainers(id),
    title TEXT NOT NULL,
    description TEXT NOT NULL,
    priority TEXT NOT NULL CHECK (priority IN ('LOW', 'MEDIUM', 'HIGH', 'CRITICAL')),
    status TEXT NOT NULL CHECK (status IN ('BACKLOG', 'IN_PROGRESS', 'IN_REVIEW', 'REVISION_REQUESTED', 'APPROVED')),
    estimated_credits REAL NOT NULL CHECK (estimated_credits >= 0),
    actual_credits REAL NOT NULL DEFAULT 0,
    is_out_of_scope INTEGER NOT NULL DEFAULT 0,
    scope_request_id TEXT REFERENCES scope_requests(id),
    version INTEGER NOT NULL DEFAULT 1,
    response_due_at TEXT NOT NULL,
    first_response_at TEXT,
    submitted_at TEXT,
    sla_due_at TEXT NOT NULL,
    response_breach_logged INTEGER NOT NULL DEFAULT 0,
    delivery_breach_logged INTEGER NOT NULL DEFAULT 0,
    at_risk_notified INTEGER NOT NULL DEFAULT 0,
    created_by TEXT NOT NULL REFERENCES users(id),
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    approved_at TEXT
);
CREATE INDEX idx_deliverables_retainer ON deliverables(retainer_id, updated_at);

CREATE TABLE ledger_entries (
    id TEXT PRIMARY KEY,
    retainer_id TEXT NOT NULL REFERENCES retainers(id),
    seq INTEGER NOT NULL,
    deliverable_id TEXT REFERENCES deliverables(id),
    entry_type TEXT NOT NULL CHECK (entry_type IN ({_ENTRY_TYPES_SQL})),
    credits_delta REAL NOT NULL,
    amount_usd REAL NOT NULL DEFAULT 0,
    note TEXT NOT NULL,
    metadata TEXT NOT NULL DEFAULT '{{}}',
    actor_id TEXT NOT NULL REFERENCES users(id),
    prev_hash TEXT NOT NULL,
    entry_hash TEXT NOT NULL,
    entry_mac TEXT NOT NULL,
    created_at TEXT NOT NULL,
    UNIQUE (retainer_id, seq)
);
{_append_only('ledger_entries')}

CREATE TABLE ledger_checkpoints (
    id TEXT PRIMARY KEY,
    retainer_id TEXT NOT NULL REFERENCES retainers(id),
    head_seq INTEGER NOT NULL,
    head_hash TEXT NOT NULL,
    mac TEXT NOT NULL,
    created_at TEXT NOT NULL
);
{_append_only('ledger_checkpoints')}

CREATE TABLE signoffs (
    id TEXT PRIMARY KEY,
    deliverable_id TEXT NOT NULL REFERENCES deliverables(id),
    retainer_id TEXT NOT NULL REFERENCES retainers(id),
    signer_id TEXT NOT NULL REFERENCES users(id),
    signer_role TEXT NOT NULL,
    on_behalf INTEGER NOT NULL DEFAULT 0,
    snapshot_json TEXT NOT NULL,
    snapshot_hash TEXT NOT NULL,
    ip TEXT,
    user_agent TEXT,
    created_at TEXT NOT NULL
);
{_append_only('signoffs')}

CREATE TABLE time_entries (
    id TEXT PRIMARY KEY,
    deliverable_id TEXT NOT NULL REFERENCES deliverables(id),
    retainer_id TEXT NOT NULL REFERENCES retainers(id),
    user_id TEXT NOT NULL REFERENCES users(id),
    hours REAL NOT NULL CHECK (hours > 0 AND hours <= 24),
    credits REAL NOT NULL CHECK (credits > 0),
    note TEXT NOT NULL DEFAULT '',
    logged_on TEXT NOT NULL,
    created_at TEXT NOT NULL
);

CREATE TABLE deliverable_activity (
    id TEXT PRIMARY KEY,
    deliverable_id TEXT NOT NULL REFERENCES deliverables(id),
    actor_id TEXT NOT NULL REFERENCES users(id),
    kind TEXT NOT NULL CHECK (kind IN ('COMMENT', 'STATUS', 'TIME', 'ATTACHMENT', 'EDIT')),
    body TEXT NOT NULL,
    created_at TEXT NOT NULL
);
CREATE INDEX idx_activity_deliverable ON deliverable_activity(deliverable_id, created_at);

CREATE TABLE attachments (
    id TEXT PRIMARY KEY,
    deliverable_id TEXT NOT NULL REFERENCES deliverables(id),
    filename TEXT NOT NULL,
    mime TEXT NOT NULL,
    size INTEGER NOT NULL,
    sha256 TEXT NOT NULL,
    storage_name TEXT NOT NULL,
    uploaded_by TEXT NOT NULL REFERENCES users(id),
    created_at TEXT NOT NULL
);

CREATE TABLE notifications (
    id TEXT PRIMARY KEY,
    user_id TEXT NOT NULL REFERENCES users(id),
    kind TEXT NOT NULL,
    title TEXT NOT NULL,
    body TEXT NOT NULL,
    link TEXT NOT NULL DEFAULT '',
    read_at TEXT,
    created_at TEXT NOT NULL
);
CREATE INDEX idx_notifications_user ON notifications(user_id, created_at);

CREATE TABLE email_outbox (
    id TEXT PRIMARY KEY,
    to_email TEXT NOT NULL,
    subject TEXT NOT NULL,
    body TEXT NOT NULL,
    status TEXT NOT NULL CHECK (status IN ('PENDING', 'SENT', 'LOGGED', 'FAILED')),
    error TEXT,
    created_at TEXT NOT NULL
);

CREATE TABLE audit_events (
    id TEXT PRIMARY KEY,
    actor_id TEXT,
    action TEXT NOT NULL,
    target TEXT NOT NULL DEFAULT '',
    ip TEXT,
    details TEXT NOT NULL DEFAULT '{{}}',
    created_at TEXT NOT NULL
);
CREATE INDEX idx_audit_created ON audit_events(created_at);
{_append_only('audit_events')}

CREATE TABLE password_resets (
    token_hash TEXT PRIMARY KEY,
    user_id TEXT NOT NULL REFERENCES users(id),
    expires_at TEXT NOT NULL,
    used_at TEXT,
    created_at TEXT NOT NULL
);

CREATE TABLE invites (
    token_hash TEXT PRIMARY KEY,
    email TEXT NOT NULL,
    full_name TEXT NOT NULL,
    role TEXT NOT NULL CHECK (role IN ('ADMIN', 'LEAD', 'CLIENT')),
    org_id TEXT REFERENCES organizations(id),
    invited_by TEXT NOT NULL REFERENCES users(id),
    expires_at TEXT NOT NULL,
    used_at TEXT,
    created_at TEXT NOT NULL
);
"""

MIGRATIONS = [(1, MIGRATION_1)]


class Database:
    def __init__(self, db_path: Path) -> None:
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self.migrate()

    @contextmanager
    def connect(self) -> Iterator[sqlite3.Connection]:
        conn = sqlite3.connect(str(self.db_path), isolation_level=None, timeout=10)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys = ON;")
        conn.execute("PRAGMA busy_timeout = 8000;")
        conn.execute("PRAGMA synchronous = NORMAL;")
        try:
            yield conn
        finally:
            conn.close()

    @contextmanager
    def transaction(self) -> Iterator[sqlite3.Connection]:
        """Connection wrapped in BEGIN IMMEDIATE ... COMMIT (ROLLBACK on error)."""
        with self.connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            try:
                yield conn
            except BaseException:
                conn.execute("ROLLBACK")
                raise
            else:
                conn.execute("COMMIT")

    def migrate(self) -> None:
        with self.connect() as conn:
            conn.execute("PRAGMA journal_mode = WAL;")
            conn.execute("CREATE TABLE IF NOT EXISTS schema_version (version INTEGER PRIMARY KEY, applied_at TEXT NOT NULL)")
            current = conn.execute("SELECT COALESCE(MAX(version), 0) FROM schema_version").fetchone()[0]
            for version, sql in MIGRATIONS:
                if version <= current:
                    continue
                conn.execute("BEGIN IMMEDIATE")
                try:
                    for statement in _split_statements(sql):
                        conn.execute(statement)
                    conn.execute(
                        "INSERT INTO schema_version (version, applied_at) VALUES (?, datetime('now'))", (version,)
                    )
                    conn.execute("COMMIT")
                except BaseException:
                    conn.execute("ROLLBACK")
                    raise


def _split_statements(script: str) -> list:
    """Split a script into statements, keeping CREATE TRIGGER ... END; blocks whole."""
    statements, buf, in_trigger = [], [], False
    for line in script.splitlines():
        stripped = line.strip()
        if not stripped and not buf:
            continue
        buf.append(line)
        upper = stripped.upper()
        if upper.startswith("CREATE TRIGGER"):
            in_trigger = True
        if in_trigger:
            if upper.endswith("END;"):
                statements.append("\n".join(buf))
                buf, in_trigger = [], False
        elif stripped.endswith(";"):
            statements.append("\n".join(buf))
            buf = []
    if buf and "".join(buf).strip():
        statements.append("\n".join(buf))
    return statements
