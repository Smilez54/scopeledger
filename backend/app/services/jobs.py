"""Background maintenance: renewals, SLA scanning, ledger checkpoints, e-mail delivery.

Runs on a daemon thread under the bundled dev server, and is also triggered
(throttled) from request handling so plain WSGI deployments keep working.
"""
import logging
import threading
import time
from datetime import datetime, timedelta, timezone

from app.core.context import AppContext
from app.services.billing_service import parse_dt, run_renewals
from app.services.ledger_service import create_checkpoint, utc_now
from app.services.notification_service import client_ids, flush_outbox, notify
from app.services.sla_service import scan_sla

log = logging.getLogger("scopeledger.jobs")
CHECKPOINT_INTERVAL = timedelta(hours=24)
THROTTLE_SECONDS = 30
_lock = threading.Lock()


def run_checkpoints(ctx: AppContext, force: bool = False) -> int:
    created = 0
    with ctx.db.connect() as conn:
        ids = [r["id"] for r in conn.execute("SELECT id FROM retainers WHERE status != 'ARCHIVED'").fetchall()]
    for rid in ids:
        with ctx.db.transaction() as conn:
            last = conn.execute(
                "SELECT created_at FROM ledger_checkpoints WHERE retainer_id = ? ORDER BY head_seq DESC LIMIT 1", (rid,)
            ).fetchone()
            if last and not force and datetime.now(timezone.utc) - parse_dt(last["created_at"]) < CHECKPOINT_INTERVAL:
                continue
            cp = create_checkpoint(ctx, conn, rid)
            if not cp:
                continue
            r = conn.execute("SELECT title, org_id FROM retainers WHERE id = ?", (rid,)).fetchone()
            notify(conn, client_ids(conn, r["org_id"]), "CHECKPOINT", "Ledger checkpoint recorded",
                   f"'{r['title']}' ledger head #{cp['head_seq']} = {cp['head_hash']}. Keep this hash: it lets you "
                   f"independently detect any later alteration of history.", link=f"ledger:{rid}", email=True)
            created += 1
    return created


def run_all(ctx: AppContext, *, force_checkpoints: bool = False) -> dict:
    result = {
        "renewals": run_renewals(ctx),
        "sla_events": scan_sla(ctx),
        "checkpoints": run_checkpoints(ctx, force=force_checkpoints),
    }
    result["emails_sent"] = flush_outbox(ctx)
    return result


def maybe_run(ctx: AppContext) -> None:
    """Throttled opportunistic run (used from request handling); never blocks the request."""
    if not ctx.settings.jobs_enabled:
        return
    now = time.monotonic()
    if now - ctx.jobs_state.get("last", 0) < THROTTLE_SECONDS:
        return
    ctx.jobs_state["last"] = now

    def work() -> None:
        if not _lock.acquire(blocking=False):
            return
        try:
            run_all(ctx)
        except Exception:  # noqa: BLE001
            log.exception("background jobs failed")
        finally:
            _lock.release()

    threading.Thread(target=work, name="scopeledger-jobs-oneshot", daemon=True).start()


def start_thread(ctx: AppContext, interval: int = 60) -> threading.Thread:
    def loop() -> None:
        while True:
            time.sleep(interval)
            try:
                with _lock:
                    run_all(ctx)
            except Exception:  # noqa: BLE001
                log.exception("background jobs failed")

    t = threading.Thread(target=loop, name="scopeledger-jobs", daemon=True)
    t.start()
    return t
