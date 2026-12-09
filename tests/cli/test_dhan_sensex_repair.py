from datetime import date, datetime
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import dhan_options_downloader as dhan
import dhan_sensex_repair as repair


class JointExpiryTests(unittest.TestCase):
    def setUp(self):
        self.folder = Path(self.enterContext(TemporaryDirectory()))
        _, start, stop = repair.WINDOW
        self.scope = list(dhan.index_series(51, "BSE_FNO", ("WEEK",), start, stop, pilot=True))
        self.key, self.endpoint, self.request = self.scope[1]
        self.day = repair.JOINT_EXPIRY_DAYS[0]
        self.daily = dict(self.request, fromDate=self.day, toDate="2025-09-24")
        self.days = self.folder / (self.key + ".days")
        self.days.mkdir()
        t = int(datetime(2025, 9, 23, 9, 15, tzinfo=dhan.IST).timestamp())
        self.t = t
        def reply(times, values):
            return {"data": {"ce": {"timestamp": times, **{f: list(values) for f in dhan.OPTION_FIELDS}}}}
        # Both candidates have zero volume. An unmatched singleton stays exactly as received.
        self.week = reply([t, t, t + 60, t + 86400], [9, 11, 17, 18])
        self.week["data"]["ce"]["volume"] = [0, 0, 0, 0]
        self.month = reply([t, t + 60], [11, 42])
        self.month["data"]["ce"]["volume"] = [0, 0]
        self.entry = dict(request=self.daily, response=self.week, retrieved_utc="2026-12-09T00:00:00Z")
        self.raw = self.days / f"{self.day}_{self.day}.raw.rejected"
        dhan.save_json(self.raw, self.entry)
        self.ref = self.folder / "MONTH_1_ATM_CALL.json"
        self.save_month()

    def save_month(self):
        dhan.save_json(self.ref, dict(endpoint=self.endpoint, request=dict(self.request, expiryFlag="MONTH"),
                                     response=self.month))

    def test_archive_lifecycle_retains_candidate_provenance_and_singletons(self):
        repair.stage_joint_expiry(self.folder, self.scope)
        with patch.object(dhan, "call_api", side_effect=AssertionError("unexpected broker query")):
            result = dhan.get_option_window(None, self.request, {self.day}, self.days)
        self.assertEqual(result["response"]["data"]["ce"]["iv"], [11, 17])
        receipt, = result["source_responses"]
        self.assertEqual(receipt["original_response"], self.week)
        self.assertEqual(receipt["resolved_source_rows"], {str(self.t): 1})
        self.assertEqual(receipt["monthly_reference"]["sha256"], dhan.digest(self.ref.read_bytes()))
        self.assertEqual(receipt["source_receipts"][0]["sha256"], dhan.digest(self.raw.read_bytes()))

    def test_no_corroboration_or_disagreeing_retries_fails_closed(self):
        self.month["data"]["ce"]["iv"][0] = 999
        self.save_month()
        with self.assertRaisesRegex(ValueError, "No corroborated"):
            repair.stage_joint_expiry(self.folder, self.scope)
        self.month["data"]["ce"]["iv"][0] = 11
        self.save_month()
        revised = json.loads(self.raw.read_bytes())
        revised["response"]["data"]["ce"]["iv"][2] += 1
        dhan.save_json(self.days / f"{self.day}_{self.day}.second.rejected", revised)
        with self.assertRaisesRegex(ValueError, "disagree between retries"):
            repair.stage_joint_expiry(self.folder, self.scope)
        self.assertFalse((self.days / (self.day + ".json")).exists())

    def test_different_contract_date_and_selector_are_rejected(self):
        for req in (dict(self.daily, expiryCode=2), dict(self.daily, securityId=13),
                    dict(self.daily, fromDate=str(date(2025, 9, 22)))):
            with self.assertRaisesRegex(ValueError, "selector"):
                repair.reconcile_day(dict(self.entry, request=req), req, {}, self.endpoint)
