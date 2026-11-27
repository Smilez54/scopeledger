# ScopeLedger ⚡

ScopeLedger is an elite agency client portal and cryptographic retainer governance platform designed for high-end digital studios. It prevents scope creep, enforces strict retainer credit limits, and tracks every scope change and sign-off inside a tamper-evident SHA-256 cryptographic audit chain.

## Features
* **Retainer & Credit Governance:** Real-time credit deduction and balance tracking mapped against monthly allocations.
* **Cryptographic Audit Ledger:** Immutable, chained SHA-256 ledger recording every allocation, debit, and scope add-on.
* **State Machine Workflows:** Controlled deliverable lifecycle transitions (Backlog → In Progress → In Review → Approved / Revision Requested) with strict Role-Based Access Control (RBAC).
* **Minimalist Apple-Inspired Design:** Built with a strict monochrome palette (`#050505`, white, greys), Inter typography, and micro-interactions.
* **Zero External Dependencies Backend:** Built purely on Python 3.10+ standard libraries and SQLite WAL mode.

## Local Quickstart

1. Navigate to the `backend/` directory:
   ```bash
   cd backend