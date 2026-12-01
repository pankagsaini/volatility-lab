"""Guards for fixed-strike research, risk units and the dated paper-entry cutoff."""

from types import SimpleNamespace

import numpy as np
import pandas as pd
import pytest

from scripts.alpha_research_calendar import lot
from scripts.alpha_research_cycles import metrics, sufficient
from scripts.alpha_research_replay import Tape, costs
from volatility_lab.core.freeze_policy import entry_decision


def test_entry_cutoff_preserves_historical_decisions():
    values = dict(minute=565, dte=4, vrp=-2, hv30=14, rr25=3)
    assert entry_decision("S2", **values, session_day="2026-12-01")[0] == "qualified"
    assert entry_decision("S2", **values, session_day="2026-12-02") == ("rule_rejected", "paper_entry_retired")
    assert entry_decision("S2", **values)[0] == "rule_rejected"


@pytest.mark.parametrize("code", ["S1", "S2", "S3", "S4", "S5", "S6"])
def test_first_post_retirement_session_has_no_paper_entries(code):
    minute = 565 if code == "S2" else 560
    vrp = -2 if code == "S2" else 3
    outcome, reason = entry_decision(code, minute=minute, dte=4, vrp=vrp, hv30=14, rr25=3, session_day="2026-12-02")
    if code in ("S3", "S6"):
        assert (outcome, reason) == ("not_scheduled", "outside_entry_schedule")
    else:
        assert (outcome, reason) == ("rule_rejected", "paper_entry_retired")


def test_contract_size_changes_apply_to_expiry():
    assert lot("BANKNIFTY", "2025-06-26") == 30
    assert lot("BANKNIFTY", "2025-07-31") == 35
    assert lot("NIFTY", "2025-01-30") == 25


def test_missing_original_strike_cannot_roll_and_zero_volume_cannot_fill():
    tape = Tape.__new__(Tape)
    tape.bars = {
        ("2025-04-01", 915): {
            (1, "CE", 101): SimpleNamespace(open=5, volume=100),
            (2, "CE", 100): SimpleNamespace(open=8, volume=0),
        }
    }
    assert tape.prices("2025-04-01", 915, [(1, "CE", 100, -1)]) is None
    assert tape.prices("2025-04-01", 915, [(2, "CE", 100, 1)]) is None
    np.testing.assert_equal(tape.prices("2025-04-01", 915, [(1, "CE", 101, 1)]), [5])


def test_stress_applies_to_each_side_of_each_order():
    a, b, q = np.array([10.0, 9.0]), np.array([11.0, 10.0]), np.array([-75, 75])
    fees, slippage, net = costs("2025-09-15", "2025-09-15", a, b, q, 2)
    assert slippage == pytest.approx(30)
    assert net == pytest.approx(-fees - slippage)
    assert fees > 80


def test_common_risk_day_and_regime_requirement():
    frame = pd.DataFrame(
        [
            dict(day=day, exit_day=day, status="closed", regime=regime, gross=net, net2=net, fees2=0.0, slip2=0.0)
            for day, regime, net in [
                ("2025-08-01", "Low", 11.0),
                ("2025-08-01", "Unknown", -4.0),
                ("2025-08-04", "Unknown", -3.0),
            ]
        ]
    )
    summary = metrics(frame, 2)
    assert (summary["trades"], summary["days"], summary["regime_identified_days"]) == (3, 2, 1)
    assert summary["pf"] == pytest.approx(7 / 3)
    assert not sufficient(dict(summary, days=35, regime_identified_days=6, known_regimes=2, without_best=1))
