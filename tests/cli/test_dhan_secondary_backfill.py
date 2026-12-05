"""Secondary history plan, resume and honest Dhan coverage."""
from datetime import date, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch

import dhan_secondary_backfill as secondary


class SecondaryHistoryTests(unittest.TestCase):
    def test_every_date_once_with_dated_exchange_and_strike_scope(self):
        latest = secondary.END - timedelta(days=1)
        jobs = list(secondary.plan())
        self.assertEqual(jobs[:3], [(s, latest, secondary.END) for s in secondary.INDICES])
        for symbol, (sid, exchange, weekly_last) in secondary.INDICES.items():
            cursor = secondary.START
            for _, left, right in sorted(w for w in jobs if w[0] == symbol):
                self.assertEqual(left, cursor)
                self.assertGreater(right, left)
                self.assertLessEqual((right - left).days, 30)
                grid = list(secondary.selectors(symbol, left, right))
                self.assertEqual(grid[0][2]["exchangeSegment"], "IDX_I")
                self.assertEqual(grid[0][2]["securityId"], str(sid))
                options = [r for _, _, r in grid[1:]]
                self.assertTrue(all(r["securityId"] == sid and r["exchangeSegment"] == exchange for r in options))
                weekly = weekly_last is None or left <= weekly_last
                self.assertEqual(len(options), 140 if weekly else 70)
                if weekly and weekly_last:
                    self.assertLessEqual(right, weekly_last + timedelta(days=1))
                self.assertEqual({r["strike"] for r in options if r["expiryCode"] == 1},
                                 {"ATM", *(f"ATM{i:+d}" for i in range(-10, 11) if i)})
                cursor = right
            self.assertEqual(cursor, secondary.END)

    def test_verified_zip_skips_and_failed_window_does_not_block_siblings(self):
        jobs = [(s, date(2026, 12, 4), secondary.END) for s in secondary.INDICES]
        names = [f"{s}_{left}_{right}.zip" for s, left, right in jobs]
        receipt = {"md5": "aaa"}
        report = {names[0]: receipt}
        mirror = Mock(archive_files={names[0]: {"md5Checksum": "aaa"}})
        def publish(folder, name, coverage, partial):
            mirror.archive_files[name] = {"md5Checksum": "ccc", "size": "101"}
        mirror.publish_window.side_effect = publish
        row = dict(rows=0, dates=[], positive_iv=0, null_iv=0, nonpositive_iv=0,
                   missing_strike=0, first=None, last=None)
        save = Mock()
        with TemporaryDirectory() as tmp, patch.object(secondary, "plan", return_value=jobs), \
                patch.object(secondary.dhan, "RUN_DEADLINE", None), \
                patch.object(secondary.dhan, "collect_bundle", side_effect=[
                    secondary.dhan.IncompleteOptionWindow({"spot": []}), {"spot": row, "MONTH_1_ATM_CALL": row}
                ]) as collect:
            root = Path(tmp)
            (root / secondary.HISTORY).mkdir()
            self.assertFalse(secondary.archive(root, mirror, report, save, None))
            self.assertEqual(collect.call_count, 2)
            self.assertEqual(report[names[1]]["unresolved"], ["spot"])
            self.assertEqual(report[names[2]]["option_rows"], 0)
            self.assertEqual(report[names[2]]["md5"], "ccc")
            self.assertEqual(save.call_count, 2)
