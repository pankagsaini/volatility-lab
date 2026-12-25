"""Offline SQLite contract tests for the read-only D1 retention proof."""
from datetime import datetime
from hashlib import sha256
import json
from pathlib import Path
import sqlite3
import unittest
from unittest.mock import patch

from scripts.retention_audit import compare
from scripts.retention_proof import _schedule, snapshot

SCHEMA = Path(__file__).resolve().parents[2] / "operations" / "iv-backup"
DAY, LATER = "2026-12-17", "2026-12-24"
PREFIX = "d1-export/v1/" + DAY
START = int(datetime.fromisoformat(DAY + "T00:00:00+05:30").timestamp()) * 1000
SLOTS = [START + i * 60_000 for i in (555, 556, 930, 931)]


class TestRetentionProof(unittest.TestCase):
    def setUp(self):
        self.db = {}
        for key in ("NIFTY", "SENSEX", "EOD_SENSEX"):
            db = self.db[key] = sqlite3.connect(":memory:")
            self.addCleanup(db.close)
            db.row_factory = sqlite3.Row
            db.executescript((SCHEMA / ("buffer.sql" if key.startswith("EOD") else "schema.sql")).read_text())
        self.main, self.tmp = self.db["SENSEX"], self.db["EOD_SENSEX"]
        self.reads = 0

    def read(self, binding, sql, params=()):
        self.assertNotIn("payload", sql.lower())
        return self.indexed(binding, sql, params)

    def indexed(self, binding, sql, params=()):
        db = self.db[binding]
        self.assertTrue(sql.startswith("SELECT "))
        self.assertNotIn("SELECT *", sql if db is self.tmp else "")
        for step in db.execute("EXPLAIN QUERY PLAN " + sql, params):
            self.assertIn("SEARCH", step[3])
        self.reads += 1
        return [dict(row) for row in db.execute(sql, params)]

    def put(self, path, value):
        db = self.db["NIFTY"] if path.startswith("hours/") else self.main
        db.execute("INSERT OR REPLACE INTO daily VALUES (?,?)", (path, json.dumps(value)))

    def seed(self):
        a, b, c, d = SLOTS
        self.put("hours/" + DAY, {"BFO": [[a, b + 60_000], [c, d]]})
        self.put("listed/" + DAY, [DAY, LATER])
        self.files = []
        for clock, missing in (("0915", ["0915", True, False, False]), ("1530", ["1530", False, True, False])):
            digest = sha256(clock.encode()).hexdigest()
            stats = dict(expected=2, chains=2-int(missing[2]), books=2, front=2-int(missing[1]), full=1, missing=[missing])
            self.files.append(dict(name=f"{DAY}-SENSEX-{clock}-{digest}.vl1", hash=digest, size=333, stats=stats))
        self.seal()
        for t in SLOTS:
            expiry = DAY if t < c else LATER
            self.main.execute("INSERT INTO iv VALUES (?,?, 'SENSEX', ?,?, 10,10,'call','put',?,10,'[]')",
                              (t, expiry, t, t, None if t == a else 10))
            self.tmp.execute("INSERT INTO chains VALUES (?,?,'SENSEX',?,?,X'FF')", (t, expiry, t, t))
            self.tmp.execute("INSERT INTO books VALUES (?,'reference','SENSEX',?,?,1,1,1,1,X'FF')", (t, t, t))
        self.tmp.execute("INSERT INTO books VALUES (?,?,'SENSEX',?,?,1,1,1,1,X'FF')", (c, DAY, c, c))

    def seal(self):
        for key, file in zip(("0915", "1530"), self.files, strict=True):
            self.put(PREFIX + "/" + key, file)
        body = dict(day=DAY, symbol="SENSEX", source="Upstox via Cloudflare", slots=SLOTS, files=self.files)
        raw = json.dumps(body, separators=(",", ":")).encode()
        digest = sha256(raw).hexdigest()
        receipt = dict(hash=digest, size=len(raw), name=f"{DAY}-SENSEX-manifest-{digest}.json")
        self.put(PREFIX, dict(done=True, next=4, expected=4, receipt=receipt))

    def proof(self):
        return snapshot(self.read, "SENSEX", DAY)

    def test_evening_requires_all_verified_keys_without_more_reads(self):
        self.seed()
        self.assertRaises(ValueError, snapshot, self.read, "SENSEX", DAY, before=True)
        for t in SLOTS:
            for expiry in ([DAY, LATER] if t < SLOTS[2] else [LATER]):
                self.tmp.execute("INSERT OR IGNORE INTO chains VALUES (?,?,'SENSEX',?,?,X'FF')", (t, expiry, t, t))
                self.tmp.execute("INSERT OR IGNORE INTO books VALUES (?,?,'SENSEX',?,?,1,1,1,1,X'FF')", (t, expiry, t, t))
        self.reads = 0
        prior = self.proof()
        calls = self.reads
        self.assertEqual(snapshot(self.read, "SENSEX", DAY, before=True), prior)
        self.assertEqual(self.reads, 2*calls)
        self.tmp.execute("DELETE FROM chains WHERE minute=?", (SLOTS[2],))
        snapshot(self.read, "SENSEX", DAY, before=True)  # partial block stays protected
        self.tmp.execute("DELETE FROM books WHERE label='reference' AND minute=?", (SLOTS[0],))
        self.assertRaises(ValueError, snapshot, self.read, "SENSEX", DAY, before=True)
        self.proof()  # after cleanup a smaller inventory is expected

    def test_only_indexed_target_reads_and_safe_comparison_after_cleanup(self):
        self.seed()
        before = self.proof()
        self.assertEqual(self.reads, 11)
        self.assertEqual((before["status"], before["ivRows"]), ("sealed", 4))
        self.assertEqual((before["chains"]["eligible"], before["chains"]["protected"]), (2, 2))
        self.assertEqual((before["books"]["eligible"], before["books"]["protected"]), (4, 1))
        self.assertNotIn(DAY, json.dumps(before, allow_nan=False))
        self.tmp.execute("DELETE FROM chains WHERE minute<?", (SLOTS[2],))
        self.tmp.execute("DELETE FROM books WHERE label='reference'")
        after = self.proof()
        for table in ("chains", "books"):
            before[table]["eligible"] = 0
        self.assertEqual(before, after)
        self.main.execute("UPDATE iv SET strikes='[1]'")
        self.assertNotEqual(after["ivHash"], self.proof()["ivHash"])
        self.tmp.execute("UPDATE chains SET expiry=? WHERE minute=?", (DAY, SLOTS[2]))
        self.assertNotEqual(after["chains"]["protectedHash"], self.proof()["chains"]["protectedHash"])

    @patch("scripts.retention_proof.REVIEW_DATE", DAY)
    def test_protected_contents_survive_cleanup_with_no_extra_queries(self):
        self.seed()
        prior = snapshot(self.indexed, "SENSEX", DAY)
        self.assertEqual(self.reads, 11)
        self.assertNotIn("protected_body", json.dumps(prior))
        self.tmp.execute("DELETE FROM chains WHERE minute<?", (SLOTS[2],))
        self.tmp.execute("DELETE FROM books WHERE label='reference'")
        current = snapshot(self.indexed, "SENSEX", DAY)
        self.assertEqual(self.reads, 22)
        self.assertEqual(compare(prior, current), ("removed", 6))
        for table in ("chains", "books"):
            with self.subTest(table=table):
                self.tmp.execute(f"UPDATE {table} SET payload=X'FE'")
                self.assertRaises(ValueError, compare, prior, snapshot(self.indexed, "SENSEX", DAY))
                self.tmp.execute(f"UPDATE {table} SET payload=X'FF'")
        self.tmp.execute("UPDATE books SET usable=0")
        self.assertRaises(ValueError, compare, prior, snapshot(self.indexed, "SENSEX", DAY))

    def test_no_session_requires_absence_of_all_evidence(self):
        self.assertEqual(self.proof(), {"status": "no_session"})
        self.main.execute("INSERT INTO incidents VALUES (?, 'capture', 'failed')", (SLOTS[0],))
        self.assertRaises(ValueError, self.proof)
        self.main.execute("DELETE FROM incidents")
        self.put("hours/" + DAY, {"BFO": [[SLOTS[0], SLOTS[1]]]})
        self.assertRaises(ValueError, self.proof)

    def test_unexpected_targets_rejected_before_read(self):
        for symbol, day in (("UNKNOWN", DAY), ("NIFTY", "2026-12-16"), ("SENSEX", "2027-02-29")):
            self.assertRaises(ValueError, snapshot, self.read, symbol, day)
        self.assertEqual(self.reads, 0)

    def test_schedule_limit_and_invalid_segment_boundaries(self):
        start = SLOTS[0]
        end = start + 479 * 60_000
        slots, cutoff = _schedule({"NFO": [[start, end]]}, "NIFTY", START)
        self.assertEqual((len(slots), cutoff), (480, SLOTS[2]))
        for windows in ([[start, end + 60_000]], [[start, end + 1]], [[start, end], [end, end + 60_000]],
                        [[START - 60_000, START]], [[START + 86_340_000, START + 86_400_000]]):
            self.assertRaises(ValueError, _schedule, {"NFO": windows}, "NIFTY", START)

    def test_duplicate_results(self):
        self.seed()
        for table in ("chains", "books", "iv", "daily"):
            def repeated(binding, sql, params):
                rows = self.read(binding, sql, params)
                return rows + rows[:1] if f"FROM {table} " in sql else rows

            self.assertRaises(ValueError, snapshot, repeated, "SENSEX", DAY)

    def test_corrupt_or_missing_evidence(self):
        self.seed()
        for db, statement in (
            (self.main, "UPDATE daily SET data=json_set(data,'$.receipt.size',1) WHERE id='" + PREFIX + "'"),
            (self.main, "UPDATE daily SET data=json_set(data,'$.receipt.name','wrong') WHERE id='" + PREFIX + "'"),
            (self.main, "UPDATE daily SET data=json_set(data,'$.size',999) WHERE id LIKE '%/0915'"),
            (self.main, "DELETE FROM daily WHERE id LIKE '%/1530'"),
            (self.main, "DELETE FROM iv"),
            (self.main, "DELETE FROM iv WHERE expiry='2026-12-24'"),
            (self.main, "UPDATE iv SET put_iv=NULL"),
            (self.main, "UPDATE iv SET symbol='NIFTY'"),
            (self.tmp, "UPDATE chains SET expiry='2026-02-30'"),
            (self.tmp, "UPDATE books SET label='unknown' WHERE label='reference'"),
            (self.tmp, "UPDATE chains SET minute=minute+1,requested_ms=minute+1,received_ms=minute+1"),
        ):
            with self.subTest(statement=statement):
                db.execute("SAVEPOINT broken")
                db.execute(statement)
                self.assertRaises(ValueError, self.proof)
                db.execute("ROLLBACK TO broken")
                db.execute("RELEASE broken")

    def test_resealed_invalid_stats_and_labels(self):
        self.seed()
        stats = self.files[1]["stats"]
        stats.update(chains=2, books=1, missing=[["1530", False, False, True]])
        self.seal()
        self.assertEqual(self.proof()["books"]["protected"], 3)
        for field, bad in (("books", 2), ("expected", True), ("missing", [["1531", False, True, 0]])):
            old = stats[field]
            stats[field] = bad
            self.seal()
            self.assertRaises(ValueError, self.proof)
            stats[field] = old
        self.files[0]["name"] = "wrong.vl1"
        self.seal()
        self.assertRaises(ValueError, self.proof)
