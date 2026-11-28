#!/usr/bin/env python3
"""Operational CLI.

    python manage.py create-admin --email you@studio.com --name "Your Name"
    python manage.py run-jobs
    python manage.py verify-ledger [--retainer ret_xxx]
"""
import argparse
import getpass
import sys
import uuid
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from app.core import validation as v  # noqa: E402
from app.core.config import get_settings  # noqa: E402
from app.core.context import AppContext  # noqa: E402
from app.core.errors import AppError  # noqa: E402
from app.core.security import RateLimiter, hash_password, validate_password_strength  # noqa: E402
from app.db.database import Database  # noqa: E402
from app.db.seed import bootstrap  # noqa: E402
from app.services.jobs import run_all  # noqa: E402
from app.services.ledger_service import utc_now, verify_ledger_chain  # noqa: E402


def make_ctx() -> AppContext:
    settings = get_settings()
    ctx = AppContext(settings=settings, db=Database(settings.db_path), limiter=RateLimiter())
    bootstrap(ctx)
    return ctx


def create_admin(args) -> int:
    ctx = make_ctx()
    try:
        email = v.email({"email": args.email})
        password = args.password or getpass.getpass("Password: ")
        if not args.password and password != getpass.getpass("Repeat password: "):
            print("Passwords do not match.", file=sys.stderr)
            return 1
        validate_password_strength(password)
    except AppError as err:
        print(err.message, file=sys.stderr)
        return 1
    with ctx.db.transaction() as conn:
        if conn.execute("SELECT 1 FROM users WHERE email = ?", (email,)).fetchone():
            print("A user with that email already exists.", file=sys.stderr)
            return 1
        conn.execute(
            "INSERT INTO users (id, email, full_name, role, org_id, password_hash, created_at) "
            "VALUES (?, ?, ?, 'ADMIN', NULL, ?, ?)",
            (f"usr_{uuid.uuid4().hex[:10]}", email, args.name, hash_password(password), utc_now()),
        )
    print(f"Admin {email} created.")
    return 0


def verify_ledgers(args) -> int:
    ctx = make_ctx()
    bad = 0
    with ctx.db.connect() as conn:
        ids = [args.retainer] if args.retainer else [r["id"] for r in conn.execute("SELECT id FROM retainers")]
        for rid in ids:
            res = verify_ledger_chain(ctx, conn, rid)
            print(f"{rid}: {'OK' if res['valid'] else 'BROKEN'} {res}")
            bad += not res["valid"]
    return 1 if bad else 0


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    a = sub.add_parser("create-admin")
    a.add_argument("--email", required=True)
    a.add_argument("--name", required=True)
    a.add_argument("--password", help="omit to be prompted securely")
    a.set_defaults(fn=create_admin)
    j = sub.add_parser("run-jobs")
    j.set_defaults(fn=lambda _a: print(run_all(make_ctx())) or 0)
    vl = sub.add_parser("verify-ledger")
    vl.add_argument("--retainer")
    vl.set_defaults(fn=verify_ledgers)
    args = ap.parse_args()
    return args.fn(args)


if __name__ == "__main__":
    sys.exit(main())
