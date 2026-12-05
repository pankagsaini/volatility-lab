"""The Dhan recovery probe shares the quota and survives runner handoff."""
from concurrent.futures import ThreadPoolExecutor
import json
import sys
from threading import Event
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import dhan_options_downloader as worker


class CooldownTests(unittest.TestCase):
    def setUp(self):
        self.now = 1000.0
        self.ledger = Path(self.enterContext(TemporaryDirectory())) / "budget.json"
        self.enterContext(patch.object(worker, "monotonic", side_effect=lambda: self.now))
        self.enterContext(patch.object(worker, "wall_time", side_effect=lambda: self.now))
        self.enterContext(patch.object(worker, "sleep", side_effect=self.advance))
        self.pacer = worker.DownloadPacer(self.ledger)
        self.enterContext(patch.object(worker, "request_pacer", self.pacer, create=True))

    def advance(self, seconds):
        self.now += seconds

    def saved(self):
        return json.loads(self.pacer.cooldown_file.read_bytes())

    def test_normal_request_starts_are_spaced_across_all_callers(self):
        starts = []
        for _ in range(8):
            with self.pacer.request_slot(True) as generation:
                starts.append(self.now)
                self.pacer.success(generation)
        for i, start in enumerate(starts):
            self.assertAlmostEqual(start, 1000.0 + i * 0.22)

    def test_concurrent_reservations_wait_for_drive_without_blocking_pacer(self):
        writing, release = Event(), Event()
        mirror = Mock()

        def upload(path):
            self.assertEqual(json.loads(path.read_bytes()), {"0": 500})
            writing.set()
            self.assertTrue(release.wait(3))

        mirror.maybe_sync_metadata.side_effect = upload
        with patch.object(worker, "DRIVE_MIRROR", mirror), ThreadPoolExecutor(3) as pool:
            first = pool.submit(self.pacer.reserve)
            self.assertTrue(writing.wait(3))
            second = pool.submit(self.pacer.reserve)
            try:
                self.assertEqual(self.pacer.remaining, 0)
                pool.submit(self.pacer.halt, ValueError("stopped")).result(timeout=2)
            finally:
                release.set()
            self.assertEqual((first.result(), second.result()), (0, 0))
        mirror.maybe_sync_metadata.assert_called_once()
        self.assertEqual(self.pacer.remaining, 500)
        with self.assertRaisesRegex(ValueError, "stopped"):
            self.pacer.wait()

    def test_budget_caps_last_batch_and_failed_drive_write_releases_no_slots(self):
        self.ledger.write_text(json.dumps({"0": worker.DAILY_BUDGET - 10_000 - 17}))
        mirror = Mock()
        mirror.maybe_sync_metadata.side_effect = OSError("upload failed")
        with patch.object(worker, "DRIVE_MIRROR", mirror), self.assertRaises(OSError):
            self.pacer.wait()
        self.assertEqual(self.pacer.remaining, 0)
        self.assertEqual(json.loads(self.ledger.read_bytes()), {"0": 90_000})
        self.assertGreater(self.pacer.reserve(), 0)

    def test_only_one_probe_and_old_success_cannot_unlock_it(self):
        old = self.pacer.wait()
        self.pacer.throttle(old, exhausted=True)
        self.now += 60
        with self.pacer.request_slot(True) as probe:
            self.pacer.success(old)
            self.advance(5)  # The normal request spacing has already elapsed.
            with patch.object(worker, "sleep", side_effect=AssertionError("waiting for probe")):
                with self.assertRaisesRegex(AssertionError, "waiting for probe"):
                    self.pacer.wait()
            self.pacer.success(probe)
        self.assertEqual(self.saved()["probe_backoff"], 0)
        self.assertGreater(self.pacer.interval, worker.REQUEST_INTERVAL)

    def test_real_request_loop_short_retries_then_adaptive_probe(self):
        session = Mock(headers={})
        starts = []

        def send(*args, **kwargs):
            starts.append(self.now)
            ok = len(starts) == 9
            return SimpleNamespace(status_code=200 if ok else 429, headers={},
                                   json=lambda: {"result": "ok"} if ok else {"errorCode": "DH-904"})

        session.request.side_effect = send
        self.assertEqual(worker.call_api(session, "charts/rollingoption", {}), {"result": "ok"})
        self.assertEqual([b - a for a, b in zip(starts, starts[1:])], [2, 4, 8, 16, 60, 120, 240, 480])
        self.assertEqual(self.saved()["probe_backoff"], 0)
        self.assertEqual(self.pacer.remaining, 500 - len(starts))

    def test_broker_deadline_survives_restart_and_profile_does_not_clear_it(self):
        self.pacer.throttle(self.pacer.wait(), broker_wait=1800, http_status=429)
        self.assertEqual(self.saved()["broker_retry_after_seconds"], 1800)
        self.assertEqual(self.saved()["http_status"], 429)
        restarted = worker.DownloadPacer(self.ledger)
        with restarted.request_slot(False) as generation:
            self.assertEqual(self.now, 2800)
            restarted.success(generation, data_request=False)
        self.assertGreater(restarted.probe_backoff, 0)
        with restarted.request_slot(True) as generation:
            restarted.throttle(generation, exhausted=True)
        self.assertEqual(self.saved()["retry_at"], self.now + 120)
        self.assertEqual(self.saved()["probe_backoff"], 120)
        self.assertEqual(worker.broker_retry_after("Thu, 01 Jan 1970 01:00:00 GMT"), 3600 - self.now)
        self.assertIsNone(worker.broker_retry_after("invalid"))

    def test_late_broker_header_cannot_be_cleared_by_inflight_success(self):
        stale = self.pacer.wait()
        self.pacer.throttle(stale, exhausted=True)
        with self.pacer.request_slot(True) as probe:
            self.pacer.throttle(stale, broker_wait=600)
            self.pacer.success(probe)
        self.assertEqual(self.saved()["retry_at"], self.now + 600)
        self.assertEqual(self.pacer.probe_backoff, 60)

    def test_rejected_selector_releases_probe_and_keeps_single_probe_mode(self):
        self.pacer.throttle(self.pacer.wait(), exhausted=True)
        with self.assertRaises(ValueError), self.pacer.request_slot(True):
            raise ValueError("unusable response")
        self.assertFalse(self.pacer.probe_in_flight)
        with self.pacer.request_slot(True) as generation:
            self.pacer.success(generation)
        self.assertEqual(self.pacer.probe_backoff, 0)

    def test_daily_budget_can_delay_a_due_probe(self):
        self.pacer.throttle(self.pacer.wait(), exhausted=True)
        self.pacer.remaining = 0
        self.ledger.write_text(json.dumps({"0": worker.DAILY_BUDGET}))
        self.now += 60
        with patch.object(worker, "sleep", side_effect=AssertionError("waiting for budget")):
            with self.assertRaisesRegex(AssertionError, "waiting for budget"):
                self.pacer.wait()
        self.assertFalse(self.pacer.probe_in_flight)
        self.assertEqual(self.pacer.remaining, 0)


class CheckpointQueueTests(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(TemporaryDirectory()))
        self.enterContext(patch.dict(sys.modules, {"googleapiclient.discovery": SimpleNamespace(build=Mock())}))
        self.enterContext(patch.object(worker.DriveMirror, "_ensure_folder", return_value="folder"))
        self.enterContext(patch.object(worker.DriveMirror, "_list_children", return_value={}))
        self.mirror = worker.DriveMirror("stage", root, None, history_name="history")
        self.addCleanup(self.mirror.uploader.shutdown)
        self.folder = root / "history"
        self.partial = self.folder / "window.in-progress"
        self.partial.mkdir(parents=True)
        self.started, self.release = Event(), Event()
        self.addCleanup(self.release.set)
        self.uploaded = []

    def upload(self, parent, path, mime, **kwargs):
        if path.name == "first.batch":
            self.started.set()
            self.assertTrue(self.release.wait(3))
        self.uploaded.append(path.name)
        return {"id": path.name}

    def enqueue(self):
        self.mirror.checkpoint_receipt(self.partial / "first.batch")
        self.assertTrue(self.started.wait(3))
        self.mirror.checkpoint_series(self.partial, "last")

    def test_publish_drains_receipts_and_series_before_committing_zip(self):
        with patch.object(self.mirror, "_upload_file", side_effect=self.upload), ThreadPoolExecutor(1) as pool:
            self.enqueue()
            publishing = pool.submit(self.mirror.publish_window, self.folder, "window.zip",
                                     self.folder / "coverage.csv", self.partial.name)
            self.assertFalse(publishing.done())
            self.release.set()
            publishing.result(timeout=3)
        self.assertEqual(self.uploaded, ["first.batch", "last.json", "coverage.csv", "window.zip"])

    def test_runtime_handoff_drains_remaining_uploads_and_surfaces_failure(self):
        def upload(parent, path, mime, **kwargs):
            result = self.upload(parent, path, mime, **kwargs)
            if path.name == "first.batch":
                raise OSError("Drive write failed")
            return result
        with patch.object(self.mirror, "_upload_file", side_effect=upload), \
                patch.object(self.mirror, "_push_tree") as handoff, ThreadPoolExecutor(1) as pool:
            self.enqueue()
            flushing = pool.submit(self.mirror.push_in_progress_all)
            self.release.set()
            with self.assertRaisesRegex(OSError, "Drive write failed"):
                flushing.result(timeout=3)
            handoff.assert_not_called()
        self.assertEqual(self.uploaded, ["first.batch", "last.json"])
