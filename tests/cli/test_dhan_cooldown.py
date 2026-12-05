"""The Dhan recovery probe shares the quota and survives runner handoff."""
import json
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
        self.assertEqual(starts, [1000.0 + i / 4 for i in range(8)])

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
        self.assertEqual(self.pacer.remaining, 100 - len(starts))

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
