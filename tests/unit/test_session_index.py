import hashlib
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase

from scripts.session_index import index


class DateIndexTests(TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.file = self.root / "NIFTY-2026-12-04.json"
        self.file.write_bytes(b"{}\r\n")
        self.row = {"symbol": "NIFTY", "date": "2026-12-04", "file": self.file.name,
                    "sha256": hashlib.sha256(b"{}\n").hexdigest()}

    def render(self, *rows):
        (self.root / "manifest.json").write_text(json.dumps({"sessions": rows}), encoding="utf8")
        return index(self.root)

    def test_no_inferred_records(self):
        table = self.render(self.row)
        self.assertIn(f"[NIFTY](backtest/replay/{self.file.name})", table)
        self.assertNotIn("[SENSEX](", table)

    def test_reject_duplicates_wrong_dates_and_tampering(self):
        for records in [(self.row, self.row), (dict(self.row, date="2026-12-05"),),
                        (dict(self.row, sha256="0" * 64),)]:
            with self.subTest(records=records), self.assertRaises(ValueError):
                self.render(*records)

    def test_unlisted_file(self):
        (self.root / "unknown.json").write_text("{}")
        with self.assertRaises(ValueError):
            self.render(self.row)
