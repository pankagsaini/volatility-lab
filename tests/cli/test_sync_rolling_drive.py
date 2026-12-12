"""Eligibility for publishing historical Drive windows to Rolling Backtest."""
import hashlib
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch

import sync_rolling_drive as sync
import dhan_secondary_backfill as secondary


class RollingDriveTests(unittest.TestCase):
    def test_secondary_requires_atomic_receipt_checksum_and_size(self):
        name = "SENSEX_2026-12-04_2026-12-05.zip"
        item = {"size": "3120", "md5Checksum": "b" * 32}
        self.assertTrue(sync.accepted(name, item, {"bytes": 3120, "md5": "b" * 32}, False))
        for receipt in ({}, {"state": "before_relaunch"}, {"md5": "b" * 32, "bytes": 20},
                        {"md5": "a" * 32, "bytes": 3120}):
            self.assertFalse(sync.accepted(name, item, receipt, False))
        self.assertFalse(sync.accepted(name + ".part", item, {"bytes": 3120, "md5": "b" * 32}, False))

    def test_primary_requires_audited_receipt_in_primary_folder(self):
        name = "NIFTY_2026-11-01_2026-11-27.zip"
        item = {"size": "10", "md5Checksum": "b" * 32}
        receipt = {"sha256": "a" * 64, "corrupt_members": {}}
        self.assertTrue(sync.accepted(name, item, receipt, True))
        self.assertFalse(sync.accepted(name, item, {"sha256": "a"*64}, True))
        self.assertFalse(sync.accepted(name, item, receipt, False))
        self.assertFalse(sync.accepted(name, item, dict(receipt, corrupt_members={"spot": "bad"}), True))

    def test_missing_close_receipt_revokes_published_inputs_before_failing(self):
        root, dest, index, secondary = "root", "dest", "index", "secondary"
        files = {root: {sync.DEST: {"id": dest}, "index-candles-1m": {"id": index},
                        sync.HISTORY: {"id": secondary}, sync.PRIMARY: {"id": "options"}},
                 dest: {}, index: {}, secondary: {"index-candles-1m": {"id": "other-index"}},
                 "other-index": {}, "options": {}}
        blobs = {}

        def add(parent, name, content):
            raw = json.dumps(content).encode()
            blobs[name] = raw
            files[parent][name] = {"id": name, "md5Checksum": hashlib.md5(raw).hexdigest()}

        add(root, "offline-integrity-summary.json", {})
        add(secondary, "progress.json", {})
        add(dest, "catalog.json", {"schema": 1, "windows": {},
                                  "closes": {"NIFTY": {"2026-11-17": 25000}},
                                  "closeSources": {"NIFTY": ["c"*64, "d"*32]}})
        mirror = Mock(history_id=dest)
        mirror._list_children.side_effect = files.__getitem__
        mirror._download_file.side_effect = lambda key, path: path.write_bytes(blobs[key])
        updates = []

        def upload(folder, path, mime, **kwargs):
            updates.append(json.loads(path.read_bytes()))
            return files[folder][path.name]

        mirror._upload_file.side_effect = upload
        with TemporaryDirectory() as folder, patch.object(sync, "verify_destination"), \
                patch.object(sync.dhan, "DriveMirror", return_value=mirror), \
                patch.object(sync, "drive_retry", side_effect=lambda call: call()):
            with self.assertRaisesRegex(ValueError, "verification failed"):
                sync.sync(root, Mock(), Path(folder))
        self.assertEqual(len(updates), 1)
        self.assertEqual(updates[0]["closes"], {})
        self.assertEqual(updates[0]["closeSources"], {})

    def test_close_source_needs_a_valid_receipt_and_matching_file(self):
        name = "FINNIFTY_1minute.csv.zip"
        receipt = {"file": name, "md5": "b"*32}
        listing = {name: {"md5Checksum": "b"*32}}
        self.assertEqual(sync.close_source("FINNIFTY", receipt, listing, False), (name, ["b"*32, "b"*32]))
        for bad, files in [(None, listing), (receipt, {}), (dict(receipt, md5="a"*32), listing),
                           (dict(receipt, file="OTHER_1minute.csv.zip"), listing)]:
            with self.assertRaises(ValueError):
                sync.close_source("FINNIFTY", bad, files, False)

    def test_dispatch_targets_master_and_preserves_download_on_api_failure(self):
        env = dict(GITHUB_TOKEN="fixture", QUEUE_ROLLING_SYNC="true", GITHUB_REF="refs/heads/master",
                   GITHUB_REPOSITORY="owner/lab")
        with patch.dict(secondary.os.environ, env, clear=True), patch("requests.post") as dispatch:
            dispatch.return_value = Mock()
            secondary.queue_rolling_sync()
            self.assertTrue(dispatch.call_args.args[0].endswith("/owner/lab/actions/workflows/rolling-drive.yml/dispatches"))
            self.assertEqual(dispatch.call_args.kwargs["json"], {"ref": "master"})
            with patch.dict(secondary.os.environ, GITHUB_REF="refs/heads/feature"):
                secondary.queue_rolling_sync()
            self.assertEqual(dispatch.call_count, 1)
