"""Secondary history plan, resume and honest Dhan coverage."""
from datetime import date, datetime, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
import hashlib
import json
import unittest
import zipfile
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

    def test_underlying_csv_preserves_verified_empty_window_and_checks_drive_checksum(self):
        left, mid, right = date(2026, 12, 3), date(2026, 12, 4), date(2026, 12, 5)
        periods = [("SENSEX", left, mid), ("SENSEX", mid, right)]
        epoch = int(datetime(2026, 12, 4, 9, 15, tzinfo=secondary.dhan.IST).timestamp())
        def candles(session, endpoint, req):
            day = req["fromDate"][:10]
            values = [] if day == str(left) else [100]
            return {**{f: values for f in secondary.dhan.SPOT_FIELDS}, "timestamp": [] if not values else [epoch]}
        files = {}
        def upload(parent, path, mime, **kwargs):
            data = path.read_bytes()
            item = {"id": parent + "/" + path.name, "md5Checksum": hashlib.md5(data).hexdigest()}
            files[item["id"]] = (item, data)
            return item
        def listing(parent):
            return {key.rsplit("/", 1)[1]: item for key, (item, _) in files.items() if key.rsplit("/", 1)[0] == parent}
        mirror = Mock(history_id="hist")
        mirror._ensure_folder.side_effect = lambda parent, name: parent + "/" + name
        mirror._list_children.side_effect = listing
        mirror._upload_file.side_effect = upload
        mirror._download_file.side_effect = lambda key, path: path.write_bytes(files[key][1])
        with TemporaryDirectory() as tmp, patch.dict(secondary.INDICES, {"SENSEX": secondary.INDICES["SENSEX"]}, clear=True), \
                patch.object(secondary, "plan", return_value=periods), patch.object(secondary.dhan, "DRIVE_MIRROR", None), \
                patch.object(secondary.dhan, "call_api", side_effect=candles) as api:
            root = Path(tmp)
            self.assertTrue(secondary.archive_spot(root, mirror, None))
            self.assertTrue(secondary.archive_spot(root, mirror, None))
            self.assertEqual(api.call_count, 2)
            saved = json.loads((root / "spot-coverage.json").read_bytes())["SENSEX"]
            self.assertEqual((saved["verified"], saved["rows"], saved["first_epoch"]), (2, 1, epoch))
            with zipfile.ZipFile(root / "index-candles-1m" / saved["file"]) as archive:
                self.assertEqual(len(archive.read(archive.namelist()[0]).splitlines()), 2)

    def test_handoff_is_signalled_only_after_the_checkpoint_reaches_drive(self):
        from unittest.mock import MagicMock

        root = Path(self.enterContext(TemporaryDirectory()))
        (root / secondary.HISTORY).mkdir()
        output = root / "github-output"
        self.enterContext(patch.dict(secondary.os.environ, {"GITHUB_OUTPUT": str(output)}))
        mirror = Mock(archive_files={})
        mirror._list_children.return_value = {}
        self.enterContext(patch.object(secondary.dhan, "DriveMirror", return_value=mirror))
        self.enterContext(patch.object(secondary.dhan, "DRIVE_MIRROR", None))
        self.enterContext(patch.object(secondary.dhan, "RUN_DEADLINE", None))
        self.enterContext(patch.object(secondary.dhan, "request_pacer", None, create=True))
        self.enterContext(patch.object(secondary.dhan, "open_dhan_session_from_env", return_value=MagicMock()))
        self.enterContext(patch.object(secondary.dhan, "call_api_with_retries",
                                      return_value={"dataPlan": "active", "clientId": "fixture"}))
        self.enterContext(patch.object(secondary, "archive_spot", side_effect=secondary.dhan.RunTimeBudgetReached))
        mirror.upload_summary.side_effect = OSError("Drive unavailable")
        with self.assertRaises(OSError):
            secondary.run(root, "staging", None)
        self.assertFalse(output.exists())

        mirror.upload_summary.side_effect = None
        secondary.run(root, "staging", None)
        self.assertEqual(output.read_text().splitlines(), ["checkpointed=true"])
        self.assertEqual(mirror.push_in_progress_all.call_count, 2)

    def test_prelisting_window_keeps_spot_and_resolves_without_broker_calls(self):
        early = ("MIDCPNIFTY", secondary.START, date(2022, 1, 4))
        overlapping = ("MIDCPNIFTY", date(2022, 1, 4), date(2022, 2, 3))
        self.assertIn(early, list(secondary.plan()))
        self.assertFalse(secondary.before_options_listing(overlapping[0], overlapping[2]))
        name = "MIDCPNIFTY_2021-12-05_2022-01-04.zip"
        report = {name: {"attempts": 1, "unresolved": ["MONTH_1_ATM_CALL"]}}
        save = Mock()
        with TemporaryDirectory() as tmp, patch.object(secondary, "plan", return_value=[early]), \
                patch.object(secondary.dhan, "collect_bundle") as fetch:
            self.assertTrue(secondary.archive(Path(tmp), Mock(archive_files={}), report, save, None))
            self.assertTrue(secondary.archive(Path(tmp), Mock(archive_files={}), report, save, None))
            self.assertEqual(report[name]["state"], "before_listing")
            self.assertNotIn("md5", report[name])
            fetch.assert_not_called()
            save.assert_called_once()
