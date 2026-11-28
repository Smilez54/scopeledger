import hashlib
import importlib.util
import json
import sqlite3
import unittest
from pathlib import Path

from helpers import ApiTestCase


def load_verifier():
    path = Path(__file__).resolve().parents[1] / "tools" / "verify_ledger.py"
    spec = importlib.util.spec_from_file_location("verify_ledger", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class LedgerTests(ApiTestCase):
    def drop_triggers(self, db):
        for t in ("ledger_entries_no_update", "ledger_entries_no_delete"):
            db.execute(f"DROP TRIGGER {t}")

    def test_seeded_chain_is_valid_and_linked(self):
        led = self.ledger()
        self.assertTrue(led["verification"]["valid"])
        entries = led["ledger_entries"]
        self.assertEqual(entries[0]["prev_hash"], "0" * 64)
        for prev, cur in zip(entries, entries[1:]):
            self.assertEqual(cur["prev_hash"], prev["entry_hash"])
            self.assertEqual(cur["seq"], prev["seq"] + 1)

    def test_database_triggers_make_ledger_append_only(self):
        with self.raw_db() as db:
            with self.assertRaises(sqlite3.DatabaseError):
                db.execute("UPDATE ledger_entries SET credits_delta = 999")
            with self.assertRaises(sqlite3.DatabaseError):
                db.execute("DELETE FROM ledger_entries")
            with self.assertRaises(sqlite3.DatabaseError):
                db.execute("DELETE FROM audit_events")
            with self.assertRaises(sqlite3.DatabaseError):
                db.execute("UPDATE signoffs SET snapshot_hash = 'x'")

    def test_edited_amount_is_detected_at_exact_entry(self):
        with self.raw_db() as db:
            self.drop_triggers(db)
            target = db.execute("SELECT id, seq FROM ledger_entries WHERE retainer_id = ? AND entry_type = 'DEBIT'",
                                (self.apex,)).fetchone()
            db.execute("UPDATE ledger_entries SET credits_delta = -1 WHERE id = ?", (target["id"],))
            db.commit()
        v = self.ledger()["verification"]
        self.assertFalse(v["valid"])
        self.assertEqual(v["reason"], "HASH_MISMATCH")
        self.assertEqual(v["broken_at_seq"], target["seq"])

    def test_rehashed_history_without_the_key_fails_mac(self):
        from app.services.ledger_service import canonical_payload
        with self.raw_db() as db:
            self.drop_triggers(db)
            row = db.execute("SELECT * FROM ledger_entries WHERE retainer_id = ? AND entry_type = 'DEBIT'",
                             (self.apex,)).fetchone()
            forged = dict(row)
            forged["credits_delta"] = -1.0
            new_hash = hashlib.sha256(canonical_payload(forged).encode()).hexdigest()
            db.execute("UPDATE ledger_entries SET credits_delta = -1, entry_hash = ? WHERE id = ?", (new_hash, row["id"]))
            db.execute("UPDATE ledger_entries SET prev_hash = ? WHERE retainer_id = ? AND seq = ?",
                       (new_hash, self.apex, row["seq"] + 1))
            db.commit()
        v = self.ledger()["verification"]
        self.assertFalse(v["valid"])
        self.assertIn(v["reason"], ("HASH_MISMATCH", "MAC_MISMATCH"))

    def test_deleted_middle_entry_is_a_sequence_gap(self):
        with self.raw_db() as db:
            self.drop_triggers(db)
            db.execute("DELETE FROM ledger_entries WHERE retainer_id = ? AND seq = 2", (self.apex,))
            db.commit()
        self.assertEqual(self.ledger()["verification"]["reason"], "SEQ_GAP")

    def test_checkpoint_detects_tail_truncation(self):
        status, data = self.post("admin", f"/api/retainers/{self.apex}/checkpoints")
        self.assertEqual(status, 201)
        self.assertEqual(self.post("admin", f"/api/retainers/{self.apex}/checkpoints")[0], 409)
        with self.raw_db() as db:
            self.drop_triggers(db)
            last = db.execute("SELECT MAX(seq) m FROM ledger_entries WHERE retainer_id = ?", (self.apex,)).fetchone()["m"]
            db.execute("DELETE FROM ledger_entries WHERE retainer_id = ? AND seq = ?", (self.apex, last))
            db.commit()
        v = self.ledger()["verification"]
        self.assertFalse(v["valid"])
        self.assertEqual(v["checkpoint_failures"][0]["reason"], "LEDGER_TRUNCATED")

    def test_export_verifies_offline_and_catches_edits(self):
        verifier = load_verifier()
        status, body, hdrs = self.call("GET", f"/api/retainers/{self.apex}/ledger/export?format=json", token=self.token("client"))
        self.assertEqual(status, 200)
        self.assertEqual(verifier.verify(body), [])
        body["entries"][2]["credits_delta"] = -1
        problems = verifier.verify(body)
        self.assertTrue(any("edited" in p for p in problems))

    def test_verifier_canonical_matches_server(self):
        from app.services.ledger_service import canonical_payload
        verifier = load_verifier()
        with self.raw_db() as db:
            for row in db.execute("SELECT * FROM ledger_entries"):
                self.assertEqual(verifier.canonical(dict(row)), canonical_payload(dict(row)))

    def test_csv_export_neutralises_formula_injection(self):
        self.post("admin", f"/api/retainers/{self.apex}/credits",
                  {"entry_type": "ADJUSTMENT", "credits": 1, "note": "=HYPERLINK(\"http://evil\")"})
        status, body, _ = self.call("GET", f"/api/retainers/{self.apex}/ledger/export?format=csv", token=self.token("admin"))
        self.assertEqual(status, 200)
        self.assertIn(b"'=HYPERLINK", body)
        self.assertNotIn(b",=HYPERLINK", body)

    def test_ledger_pagination(self):
        page = self.get("admin", f"/api/retainers/{self.apex}/ledger?limit=2&offset=1&order=desc")[1]
        self.assertEqual(len(page["ledger_entries"]), 2)
        self.assertGreater(page["total"], 2)
        self.assertGreater(page["ledger_entries"][0]["seq"], page["ledger_entries"][1]["seq"])
        self.assertTrue(page["verification"]["valid"])


if __name__ == "__main__":
    unittest.main()
