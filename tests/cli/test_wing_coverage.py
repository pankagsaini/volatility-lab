import unittest

from audit_wing_coverage import interpolate, summarize, wings
from broker_history_store import SYMBOLS


class WingCoverageTests(unittest.TestCase):
    def test_delta_bracket_averages_duplicate_deltas_and_requires_both_bounds(self):
        self.assertEqual(interpolate([(.2, 10), (.2, 12), (.3, 13)]), 12)
        self.assertIsNone(interpolate([(.3, 11)]))

    def test_missing_strike_and_selector_width(self):
        def row(k):
            return {"underlying_key": SYMBOLS["NIFTY"], "expiry": "2026-11-23",
                    "strike_price": 25000 + k * 50, "underlying_spot_price": 25001,
                    "put_options": {"instrument_key": f"NSE_FO|P{k}", "option_greeks": {"iv": 14, "delta": -.25}},
                    "call_options": {"instrument_key": f"NSE_FO|C{k}", "option_greeks": {"iv": 12, "delta": .25}}}

        observed = wings([row(k) for k in (-5, -3, 0, 2, 3, 5)], "NIFTY", "2026-11-23", 3)
        self.assertEqual(observed["capped"], 2)
        self.assertEqual(observed["k3"], 2)
        self.assertNotIn("k2", observed)
        self.assertNotIn("k5", observed)
        tied = row(0)
        tied["underlying_spot_price"] = 25025
        self.assertFalse(wings([tied], "NIFTY", "2026-11-23", 10))

    def test_change_pairs_require_contiguous_minutes_and_same_expiry(self):
        rows = [(101, "A", {"atm": 10}), (102, "A", {"atm": 12}),
                (103, "B", {"atm": 30}), (105, "B", {"atm": 80})]
        all_rows = summarize(rows)["all"]
        self.assertEqual(all_rows["change_pairs"]["atm"], 1)
        self.assertEqual(all_rows["median_abs_minute_change_pp"]["atm"], 2)
