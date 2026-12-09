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
        self.week["data"]["ce"]["spot"] = [81001, 81000, 81001, 81002]
        self.week["data"]["ce"]["strike"] = [81000] * 4
        _, spot_ep, spot_req = self.scope[0]
        spot = dict(timestamp=[t, t + 60], **{f: [81000, 81001] for f in dhan.SPOT_FIELDS})
        dhan.save_json(self.folder / "spot.json", dict(endpoint=spot_ep, request=spot_req, response=spot))
        self.month = reply([t, t + 60], [11, 42])
        self.month["data"]["ce"]["volume"] = [0, 0]
        self.month["data"]["ce"]["spot"] = [81000, 81001]
        self.month["data"]["ce"]["strike"] = [81000, 81000]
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
                repair.reconcile_day(dict(self.entry, request=req), req, {}, self.endpoint, {})

    def test_stale_monthly_duplicate_yields_to_independent_spot(self):
        fields = self.month["data"]["ce"]
        for field in dhan.OPTION_FIELDS:
            fields[field][0] = self.week["data"]["ce"][field][0]
        self.save_month()
        repair.stage_joint_expiry(self.folder, self.scope)
        receipt = json.loads((self.days / (self.day + ".json")).read_bytes())
        self.assertEqual(receipt["resolution_evidence"][str(self.t)], {"rule": "spot_and_strike", "monthly_source_row": 0})
        self.assertEqual(receipt["response"]["data"]["ce"]["iv"][0], 11)

    def test_equally_supported_zero_volume_iv_is_missing(self):
        raw = self.week["data"]["ce"]
        for field in dhan.OPTION_FIELDS:
            if field != "iv":
                raw[field][0] = raw[field][1]
        dhan.save_json(self.raw, self.entry)
        repair.stage_joint_expiry(self.folder, self.scope)
        receipt = json.loads((self.days / (self.day + ".json")).read_bytes())
        self.assertIsNone(receipt["response"]["data"]["ce"]["iv"][0])
        self.assertEqual(receipt["original_response"]["data"]["ce"]["iv"][:2], [9, 11])

    def test_same_spot_ties_use_reported_trade_or_previous_same_strike_close(self):
        raw = self.week["data"]["ce"]
        raw["spot"][:2] = [81000, 81000]
        raw["volume"][0] = 100
        take = {("first",): 0, ("second",): 1}
        groups = {self.t: [0, 1], self.t - 60: [2]}
        spots = {self.t: 81000, self.t - 60: raw["spot"][2]}
        self.assertEqual(repair.resolve_conflict(raw, self.t, take, groups, spots, 0), (0, "spot_strike_and_trade"))
        raw["volume"][0] = 0
        raw["close"][2] = 11
        self.assertEqual(repair.resolve_conflict(raw, self.t, take, groups, spots, 0), (1, "same_contract_previous_close"))
        with self.assertRaisesRegex(ValueError, "No unique SENSEX"):
            repair.resolve_conflict(raw, self.t, take, {}, spots, 0)
