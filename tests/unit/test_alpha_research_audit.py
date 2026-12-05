"""Guards for fixed-strike research, risk units and the dated paper-entry cutoff."""

from types import SimpleNamespace

import numpy as np
import pandas as pd
import pytest

from scripts.research.alpha_research_calendar import lot
from scripts.research.alpha_research_cycles import metrics, sufficient
from scripts.research.alpha_research_replay import Tape, costs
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
            (1, "CE", 101): SimpleNamespace(open=50, close=5, volume=100),
            (2, "CE", 100): SimpleNamespace(open=80, close=8, volume=0),
        }
    }
    assert tape.prices("2025-04-01", 915, [(1, "CE", 100, -1)]) is None
    assert tape.prices("2025-04-01", 915, [(2, "CE", 100, 1)]) is None
    np.testing.assert_equal(tape.prices("2025-04-01", 915, [(1, "CE", 101, 1)]), [5])


def test_unverified_expiry_and_pending_exit_block_new_replay_entries(monkeypatch):
    from datetime import date
    from scripts.research import alpha_research_replay as replay
    candidate = replay.Candidate("calendar")
    assert replay.accepts(candidate, dict(front_listed=True, back_listed=False)) == "unverified_expiry"
    assert replay.accepts(candidate, dict(front_listed=False)) == "unverified_expiry"
    sessions = {}
    for day in ("2025-08-04","2025-08-05"):
        sessions[day, 560] = dict(day=date.fromisoformat(day), atm=25000, front_listed=True, back_listed=True,
                                  dte=3, iv=15, slope=3, forward=10, regime="Low", trend="flat",
                                  expiry=date(2025,8,7), back=date(2025,8,14), rr=1, bf=1)
    tape = SimpleNamespace(symbol="NIFTY", sessions=sessions,
                           prices=lambda day, minute, legs: np.array([10,10]) if minute == 560 else None)
    monkeypatch.setattr(replay, "units", lambda *args: 75)
    result = replay.run(tape, candidate, "validation")
    assert [r["status"] for r in result] == ["unresolved_exit", "prior_position_open"]
    assert result[1]["open_since"] == result[0]["day"]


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


def test_candle_research_with_unresolved_entries_cannot_certify_drawdown():
    frame = pd.DataFrame([dict(day="2025-08-01", exit_day="2025-08-01", status="closed", regime="Low",
                               gross=12., net2=10., fees2=2., slip2=0.),
                          dict(day="2025-08-04", status="unresolved_exit", regime="Low")])
    row = metrics(frame, 2)
    assert row['unresolved'] == 1 and np.isnan(row['drawdown'])
    assert row['closed_drawdown'] == 0
    assert not sufficient(dict(row, known_regimes=2, regime_identified_days=40, pf=2))


def test_historical_option_sale_and_exercise_stt():
    from volatility_lab.backtest.broker_charges import charge
    assert charge("2022-01-03", "options", 100., 100, "sell")["STT"] == 5
    assert charge("2023-04-03", "options", 100., 100, "sell")["STT"] == 6.25
    assert charge("2026-04-02", "options", 100., 100, "exercise")["STT"] == 15
