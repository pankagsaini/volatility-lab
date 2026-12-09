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
        for symbol, (sid, exchange, _) in secondary.INDICES.items():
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
                cycles = {"MONTH", "WEEK"} if symbol == "SENSEX" else {"MONTH"}
                self.assertEqual({r["expiryFlag"] for r in options}, cycles)
                self.assertEqual(len(options), 70 * len(cycles))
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

    def test_preexisting_finnifty_weeklies_are_recovered_without_broker_requests(self):
        start, stop = date(2022, 1, 3), date(2022, 1, 4)
        window = ("FINNIFTY", start, stop)
        name = f"FINNIFTY_{start}_{stop}.zip"
        scope = list(secondary.dhan.index_series(27, "NSE_FNO", ("MONTH", "WEEK"), start, stop))
        stats = dict(rows=0, dates={}, positive_iv=0, missing_strike=0, null_iv=0,
                     nonpositive_iv=0, first=None, last=None)
        mirror = Mock(archive_files={name: {"md5Checksum": "confirmed", "size": "200"}})
        def restore(name, path):
            manifest = {"plan_hash": secondary.dhan.digest(json.dumps([secondary.dhan.VERSION, scope],
                                                                       sort_keys=True).encode()),
                        "coverage": {}, "sha256": {}}
            with zipfile.ZipFile(path, "w") as archive:
                for key, endpoint, req in scope:
                    data = json.dumps({"request": req, "endpoint": endpoint}).encode()
                    archive.writestr(key + ".json", data)
                    manifest["coverage"][key] = stats
                    manifest["sha256"][key] = secondary.dhan.digest(data)
                archive.writestr("manifest.json", json.dumps(manifest))
        mirror.restore_archive.side_effect = restore
        report = {}
        with TemporaryDirectory() as tmp, patch.object(secondary, "plan", return_value=[window]), \
                patch.object(secondary.dhan, "RUN_DEADLINE", None), patch.object(secondary.dhan, "collect_bundle") as fetch:
            root = Path(tmp)
            (root / secondary.HISTORY).mkdir()
            self.assertTrue(secondary.archive(root, mirror, report, Mock(), None))
            self.assertEqual(report[name]["md5"], "confirmed")
            fetch.assert_not_called()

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
        mirror.push_in_progress_all.side_effect = OSError("pending receipt failed")
        with self.assertRaisesRegex(OSError, "pending receipt failed"):
            secondary.run(root, "staging", None)
        self.assertFalse(output.exists())
        mirror.upload_summary.assert_not_called()

        mirror.push_in_progress_all.side_effect = None
        mirror.upload_summary.side_effect = OSError("Drive unavailable")
        with self.assertRaises(OSError):
            secondary.run(root, "staging", None)
        self.assertFalse(output.exists())

        mirror.upload_summary.side_effect = None
        secondary.run(root, "staging", None)
        self.assertEqual(output.read_text().splitlines(), ["checkpointed=true"])
        self.assertEqual(mirror.push_in_progress_all.call_count, 3)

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


class SensexProbeTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.folder = self.root / secondary.HISTORY
        self.folder.mkdir()
        self.stop = secondary.SENSEX_OPTION_RELAUNCH
        self.start = self.stop - timedelta(days=30)
        self.window = ("SENSEX", self.start, self.stop)
        self.name = f"SENSEX_{self.start}_{self.stop}.zip"
        self.report = {}
        self.mirror = Mock(archive_files={})
        self.save = Mock()
        self.enterContext(patch.object(secondary, "plan", return_value=[self.window]))
        self.enterContext(patch.object(secondary.dhan, "RUN_DEADLINE", None))
        self.enterContext(patch.object(secondary.dhan, "DRIVE_MIRROR", None))
        self.api = self.enterContext(patch.object(secondary.dhan, "call_api"))
        self.collect = self.enterContext(patch.object(secondary.dhan, "collect_bundle"))

    def candles(self, req, populated=False):
        side = "ce" if req["drvOptionType"] == "CALL" else "pe"
        day = self.stop - timedelta(days=3)
        epoch = int(datetime(day.year, day.month, day.day, 9, 15, tzinfo=secondary.dhan.IST).timestamp())
        return {"data": {side: {"timestamp": [epoch] if populated else [],
                                **{f: [100] if populated else [] for f in secondary.dhan.OPTION_FIELDS}}}}

    def archive(self):
        return secondary.archive(self.root, self.mirror, self.report, self.save, None)

    def test_four_validated_empty_responses_skip_and_survive_restart(self):
        self.api.side_effect = lambda http, ep, req: self.candles(req)
        self.assertTrue(self.archive())
        self.assertTrue(self.archive())
        calls = [call.args[2] for call in self.api.call_args_list]
        self.assertEqual(len(calls), 4)
        self.assertEqual({(r["expiryFlag"], r["drvOptionType"]) for r in calls},
                         {(c, side) for c in ("MONTH", "WEEK") for side in ("CALL", "PUT")})
        self.assertTrue(all((r["expiryCode"], r["strike"], r["fromDate"], r["toDate"]) ==
                            (1, "ATM", str(self.start), str(self.stop)) for r in calls))
        self.assertEqual(self.report[self.name], {"state": "before_relaunch", "probed_rows": 0,
                         "first_relaunch": "2023-05-15", "source": "BSE 20230327-65 / 20230427-25"})
        self.collect.assert_not_called()
        self.mirror.publish_window.assert_not_called()
        self.save.assert_called_once()
        self.assertFalse(secondary.before_relaunch("SENSEX", self.stop + timedelta(days=1)))
        self.assertFalse(secondary.before_relaunch("FINNIFTY", self.stop))
        # The same receipts must satisfy the startup fast path without opening Dhan.
        (self.folder / "progress.json").write_text(json.dumps(self.report))
        self.mirror._list_children.return_value = {"completed.json": {}}
        with patch.object(secondary.dhan, "DriveMirror", return_value=self.mirror), \
                patch.object(secondary.dhan, "open_dhan_session_from_env") as connect:
            secondary.run(self.root, "stage", None)
            connect.assert_not_called()

    def test_interrupted_probe_resumes_at_first_unanswered_selector(self):
        partial = self.folder / (self.name[:-4] + ".in-progress")
        checked = []
        def fetch(http, ep, req):
            if len(checked) == 2:
                raise secondary.dhan.RunTimeBudgetReached()
            checked.append(req)
            return self.candles(req)

        self.api.side_effect = fetch
        with patch.object(secondary.dhan, "DRIVE_MIRROR", self.mirror), \
                self.assertRaises(secondary.dhan.RunTimeBudgetReached):
            secondary.probe_sensex(None, self.start, self.stop, partial)
        self.assertEqual(self.mirror.checkpoint_receipt.call_count, 2)
        self.assertFalse(self.report)
        self.api.reset_mock()
        self.api.side_effect = lambda http, ep, req: self.candles(req)
        self.assertTrue(self.archive())
        remaining = [call.args[2] for call in self.api.call_args_list]
        self.assertEqual(len(remaining), 2)
        self.assertTrue(all(req not in checked for req in remaining))

    def test_nonempty_weekly_put_runs_full_grid_and_reuses_probe_prices(self):
        def fetch(http, ep, req):
            return self.candles(req, (req["expiryFlag"], req["drvOptionType"]) == ("WEEK", "PUT"))
        self.api.side_effect = fetch
        def full(folder, sym, start, stop, pilot, session, *, selectors, allow_empty_spot):
            grid = list(selectors)
            self.assertEqual(len(grid), 141)
            key, ep, req = next(s for s in grid if s[0] == "WEEK_1_ATM_PUT")
            days = folder / (self.name[:-4] + ".in-progress") / (key + ".days")
            recorded = secondary.dhan.get_option_window(session, req, {str(stop - timedelta(days=3))}, days)
            row = secondary.dhan.measure(recorded["response"], ep, req)
            return {"spot": row, key: row}
        self.collect.side_effect = full
        def publish(*args):
            self.mirror.archive_files[self.name] = {"md5Checksum": "checked", "size": "100"}
        self.mirror.publish_window.side_effect = publish
        self.assertTrue(self.archive())
        self.assertEqual(self.api.call_count, 4)
        self.collect.assert_called_once()
        self.assertEqual(self.report[self.name]["option_rows"], 1)
        self.assertEqual(self.report[self.name]["md5"], "checked")

    def test_malformed_throttled_or_failed_transport_never_certifies_empty(self):
        for error in ({"data": {"ce": {"timestamp": []}}}, secondary.dhan.DhanHTTPError("options", 429, "DH-904"),
                      ConnectionError("connection lost")):
            with self.subTest(error=error):
                self.report.clear()
                self.api.side_effect = [error]
                if isinstance(error, Exception):
                    with self.assertRaises(type(error)):
                        self.archive()
                else:
                    self.assertFalse(self.archive())
                    self.assertIn("unresolved", self.report[self.name])
                self.assertNotIn("state", self.report.get(self.name, {}))
                self.collect.assert_not_called()
                self.mirror.publish_window.assert_not_called()

    def test_rejected_range_uses_positive_spot_sessions_and_reuses_all_split_receipts(self):
        partial = self.folder / (self.name[:-4] + ".in-progress")
        partial.mkdir()
        _, ep, req = next(secondary.selectors(*self.window))
        day = self.stop - timedelta(days=3)
        epoch = int(datetime(day.year, day.month, day.day, 10, tzinfo=secondary.dhan.IST).timestamp())
        spot = {"timestamp": [epoch], **{f: [100] for f in secondary.dhan.SPOT_FIELDS}}
        secondary.dhan.save_json(partial / "spot.json", dict(endpoint=ep, request=req, response=spot))

        def fetch(http, ep, req):
            if req["fromDate"] == str(self.start):
                raise secondary.dhan.DhanHTTPError(ep, 400, "DH-905")
            self.assertEqual((req["fromDate"], req["toDate"]), (str(day), str(day + timedelta(days=1))))
            return self.candles(req)
        self.api.side_effect = fetch
        self.assertFalse(secondary.probe_sensex(None, self.start, self.stop, partial))
        self.assertEqual(self.api.call_count, 8)
        self.api.reset_mock()
        self.assertFalse(secondary.probe_sensex(None, self.start, self.stop, partial))
        self.api.assert_not_called()
        path = partial / "MONTH_1_ATM_CALL.json"
        saved = json.loads(path.read_bytes())
        saved["source_responses"] = []
        with self.assertRaisesRegex(ValueError, "miss spot sessions"):
            secondary.cached_probe(saved, saved["endpoint"], saved["request"], {str(day)})
