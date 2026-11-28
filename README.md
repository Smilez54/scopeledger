# ScopeLedger

Retainer governance for agencies. Clients get a portal where every credit movement, scope change and sign-off is written to a **tamper-evident, hash-chained ledger**, so neither side can quietly rewrite history, and scope creep has a paper trail.

- **Backend:** Python 3.10+ standard library only (WSGI), SQLite in WAL mode with foreign keys enforced. No dependencies to install.
- **Frontend:** vanilla ES modules, HTML and CSS. No build step, no `innerHTML` (all text is inserted as text nodes).
- **Design:** monochrome Apple-style dark UI (`#050505` / `#111` / `#1a1a1a` / `#262626`, Inter).

## Quick start

```bash
cd backend
python3 -m app.main            # http://127.0.0.1:8080
```

In development a demo dataset is seeded (through the real service layer, so the ledger is genuine):

| Role | Login | Password |
|---|---|---|
| Admin | admin@scopeledger.io | `AdminPass123!` |
| Lead | lead@scopeledger.io | `LeadPass123!` |
| Client (Apex Power) | client@apexpower.com | `ClientPass123!` |
| Client (Northwind) | client@northwind.co | `ClientPass123!` |

Run the tests: `cd backend && python3 -m unittest discover -s tests`

## How it works

| Concept | Behaviour |
|---|---|
| **Retainer** | Monthly credit allocation, hourly rate, response SLA, overage policy, rollover policy. 1 credit = `1/credits_per_hour` hours. |
| **Deliverable** | `BACKLOG → IN_PROGRESS → IN_REVIEW → APPROVED` (or `REVISION_REQUESTED`). Studio staff move work and log time; only the client (or an admin on their behalf) approves. Work under review is locked so reviewers see a stable version. |
| **Sign-off** | Approval stores a snapshot (title, description, version, credits, attachment hashes) and chains its hash into the ledger together with the debit. It proves exactly what was approved. |
| **Scope change** | Client requests work → studio quotes credits → **client approves** → only then are credits added (`SCOPE_CHANGE_ADDON`) and the deliverable created. Rejections and cancellations are chained too. Staff cannot create out-of-scope work directly. |
| **Credit guard** | `HARD_CAP` blocks starting/signing off beyond the balance, `WARN` allows and alerts, `BILL` allows and records a billable `OVERAGE` in dollars. |
| **Periods** | Monthly renewal runs automatically: unused credits expire or roll over (up to a cap), then the new allocation is posted. Billing tab shows a per-period statement; runway is forecast from burn rate. |
| **SLA** | Two clocks per deliverable: first response and delivery-to-review (stops at submission, so client review time never counts against the studio). Breaches are recorded once on the ledger and notified; live countdowns in the UI. |
| **Notifications** | In-app bell plus e-mail (SMTP, or logged in development). Daily ledger checkpoints e-mail the head hash to client users. |

### Roles

`ADMIN` manages people, clients, terms and credit adjustments and can sign off on a client's behalf (flagged as such). `LEAD` runs delivery. `CLIENT` sees only their own organization (other tenants get `404`, never `403`) and approves/rejects.

## The ledger

```
entry_hash = SHA-256( canonical_json(id, seq, retainer_id, deliverable_id, entry_type,
                      credits_delta, amount_usd, note, metadata, actor_id, prev_hash, created_at) )
entry_mac  = HMAC-SHA-256( ledger_key, entry_hash )
```

Four independent layers protect it:

1. **Chain.** Each entry commits to its predecessor, so any edit breaks every later link.
2. **Keyed signature.** Someone with only database access cannot rebuild a consistent chain without the server key.
3. **Append-only triggers.** SQLite aborts any `UPDATE`/`DELETE` on the ledger, checkpoints, sign-offs and audit log.
4. **Checkpoints.** The head hash is recorded daily and e-mailed to the client, so truncating the tail is detectable.

**Verify without trusting the server**: open *Ledger → Open Ledger Inspector* (recomputes every SHA-256 in your browser, shows hash continuity, can simulate tampering), or export JSON and run:

```bash
python3 backend/tools/verify_ledger.py ledger-ret_xxx.json --expect-head <hash from a checkpoint e-mail>
```

## Going to production

1. Generate a secret: `python3 -c "import secrets; print(secrets.token_hex(32))"`
2. Set `SCOPELEDGER_ENV=production`, `SCOPELEDGER_SECRET_KEY`, `SCOPELEDGER_PUBLIC_URL` and SMTP settings (see `backend/.env.example`). The app **refuses to start** in production without a real secret, and demo data is disabled.
3. Create the first admin: `python3 backend/manage.py create-admin --email you@studio.com --name "You"`
4. Serve behind TLS (the session cookie is `Secure` in production). Set `SCOPELEDGER_TRUST_PROXY=true` only if a proxy sets `X-Forwarded-For`.
5. Back up the SQLite file and keep `SCOPELEDGER_LEDGER_KEY` stable: rotating it invalidates existing signatures.

Docker: `docker build -t scopeledger . && docker run -p 8080:8080 -v sl-data:/data -e SCOPELEDGER_SECRET_KEY=... -e SCOPELEDGER_PUBLIC_URL=https://... scopeledger`

Notes for operators: rate limiting is in-memory per process (use one worker, or add edge limiting for multi-worker setups). Attachments are stored on disk next to the database and always served as forced downloads.

## Security model

HttpOnly + `SameSite=Strict` session cookie with a CSRF header requirement (Bearer tokens also work for API clients) · PBKDF2-SHA256 (310k iterations) with upgrade-on-login · password policy · login/reset rate limiting · no account enumeration · one-time hashed reset and invite tokens · session revocation on password change or deactivation · strict CSP, `nosniff`, `X-Frame-Options: DENY` · exact-match CORS allow-list · request body limits and validation on every endpoint · CSV export neutralises formula injection · static file server blocks traversal.

## API

`GET /api/openapi.json` describes every endpoint (generated from the route table). Errors are always `{"error": {"code", "message", "details"}}`. List endpoints accept `limit` and `offset`.

## Project layout

```
backend/app/core        config, security, validation, errors
backend/app/db          schema + migrations, seed
backend/app/services    ledger, billing, sla, workflow, accounts, notifications, jobs
backend/app/routes      declarative router and endpoints
backend/tools           verify_ledger.py (standalone, stdlib)
backend/tests           unittest suite (52 tests)
backend/manage.py       create-admin, run-jobs, verify-ledger
frontend/js             main.js, api.js, chain.js (in-browser verification), ui.js, views/
```

## Upgrading from the first prototype

The schema changed substantially (organizations, periods, scope requests, sign-offs, checkpoints, sequence numbers and MACs on ledger entries), and the prototype's database cannot be migrated in a way that preserves its hashes. Start from a fresh database file; the demo seed recreates equivalent data.
