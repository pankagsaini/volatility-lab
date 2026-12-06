"""Eligibility for publishing historical Drive windows to Rolling Backtest."""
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
        self.assertFalse(sync.accepted(name, item, receipt, False))
        self.assertFalse(sync.accepted(name, item, dict(receipt, corrupt_members={"spot": "bad"}), True))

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
