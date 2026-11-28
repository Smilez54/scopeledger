#!/usr/bin/env python3
"""Independently verify a ScopeLedger ledger export. Standard library only.

    python verify_ledger.py ledger-ret_xxx.json
    python verify_ledger.py ledger-ret_xxx.json --expect-head <64-hex hash from a checkpoint e-mail>

The script knows nothing about the ScopeLedger server: it re-computes every
SHA-256 from the exported fields, checks that each entry links to its
predecessor, that sequence numbers have no gaps, and that every checkpoint
you received still matches the chain. Exit status 0 = intact, 1 = tampering
detected, 2 = unusable input.
"""
import argparse
import hashlib
import json
import sys

GENESIS = "0" * 64


def canonical(e: dict) -> str:
    return json.dumps(
        {
            "id": e["id"],
            "seq": int(e["seq"]),
            "retainer_id": e["retainer_id"],
            "deliverable_id": e["deliverable_id"],
            "entry_type": e["entry_type"],
            "credits_delta": f"{round(float(e['credits_delta']), 4) + 0.0:.4f}",
            "amount_usd": f"{round(float(e['amount_usd']), 2) + 0.0:.2f}",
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


def verify(data: dict, expect_head: str = "") -> list:
    problems = []
    entries = data.get("entries", [])
    prev = GENESIS
    hashes = {}
    for idx, e in enumerate(entries):
        if e["seq"] != idx + 1:
            problems.append(f"seq {e['seq']}: expected {idx + 1} (gap or reorder)")
        if e["prev_hash"] != prev:
            problems.append(f"seq {e['seq']}: prev_hash does not match the previous entry")
        if hashlib.sha256(canonical(e).encode()).hexdigest() != e["entry_hash"]:
            problems.append(f"seq {e['seq']}: entry_hash does not match entry contents (edited?)")
        prev = e["entry_hash"]
        hashes[e["seq"]] = e["entry_hash"]
    for cp in data.get("checkpoints", []):
        if cp["head_seq"] > len(entries):
            problems.append(f"checkpoint {cp['id']}: ledger is shorter than checkpoint #{cp['head_seq']} (truncated?)")
        elif hashes.get(cp["head_seq"]) != cp["head_hash"]:
            problems.append(f"checkpoint {cp['id']}: head hash differs from the chain at #{cp['head_seq']}")
    if expect_head and expect_head not in hashes.values():
        problems.append("the --expect-head hash does not appear anywhere in this ledger")
    return problems


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("export_file")
    ap.add_argument("--expect-head", default="", help="hash you were e-mailed in a checkpoint notice")
    args = ap.parse_args()
    try:
        with open(args.export_file, encoding="utf-8") as fh:
            data = json.load(fh)
        problems = verify(data, args.expect_head.strip().lower())
    except (OSError, ValueError, KeyError, TypeError) as exc:
        print(f"Cannot read export: {exc}", file=sys.stderr)
        return 2
    n = len(data.get("entries", []))
    if problems:
        print(f"TAMPERING DETECTED in {n} entries:")
        for p in problems:
            print(f"  - {p}")
        return 1
    head = data["entries"][-1]["entry_hash"] if n else GENESIS
    print(f"OK: {n} entries verified. Head hash: {head}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
