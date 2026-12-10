from datetime import date, timedelta
from math import log

import pytest

from scripts.research import wing_divergence as wing


def test_lock_survives_atm_move_and_future_path_is_only_a_label():
    quotes = [["1000CE", 10, 12], ["1000PE", 10, 13], ["1100CE", 3, 12], ["900PE", 2, 14]]
    later = [["1000CE", 16, 16], ["1000PE", 6, 14], ["1100CE", 8, 16], ["900PE", 1, 17],
             ["1050CE", 10, 19], ["1050PE", 10, 21]]
    bars = [[585, 1000, quotes], [600, 1050, later]] + [[i, 1050, []] for i in range(601, 631)]
    result = wing.candle_study(bars, 50)
    assert result["atm"] == 1000 and result["atm_iv_pct"] == 20
    assert result["wing_minus_body"] == pytest.approx(log(9 / 5) - log(22 / 20))
    assert result["next_30m_rv"] == 0
    bars[-1][1] = 1100
    changed = wing.candle_study(bars, 50)
    assert changed == {**result, "next_30m_rv": pytest.approx(log(1100 / 1050)**2)}
    assert wing.candle_study(bars[:-1], 50)["status"] == "incomplete 30-minute spot path"
    later[3][1] = None
    assert wing.candle_study(bars, 50)["status"] == "missing fixed-strike marks"
    with pytest.raises(ValueError, match="Duplicate minute"):
        wing.candle_study(bars + bars[:1], 50)


def test_wings_must_bracket_delta_on_the_correct_side():
    chain = [[k, 0, 0, d, 0, 0, 0, 0, d - 1] for k, d in
             [(800, .89), (900, .78), (1000, .51), (1100, .22), (1200, .15)]]
    assert wing.nearest_wing(chain, 1000, "CE") == 1100
    assert wing.nearest_wing(chain, 1000, "PE") == 900
    assert wing.nearest_wing(chain[:-1], 1000, "CE") is None


@pytest.mark.parametrize("delay,bid,size,ok", [
    (5000, 9, 50, True), (5001, 9, 50, False), (-1, 9, 50, False),
    (0, 10, 50, False), (0, 11, 50, False), (0, 9, 49, False), (60001, 9, 50, False),
])
def test_synchronous_books(delay, bid, size, ok):
    at = "2026-12-08T09:44:59+05:30"
    ms = int(wing.datetime.fromisoformat(at).timestamp() * 1000)
    point = {"at": at, "quoteEvidence": {"1000": [
        [None, ms, 8, 10, 50, 50], [None, ms-delay, bid, 10, 50, size]]}}
    assert bool(wing.book_mids(point, [(1000, "CE"), (1000, "PE")], 50)) is ok


def test_walk_forward_uses_prior_training_and_excludes_partial_december():
    rows = [dict(symbol="NIFTY", day=str(date(2021, 12, 1) + timedelta(days=i)), status="usable",
                 atm_iv_pct=12+i % 7, wing_minus_body=(-1)**i, next_30m_rv=1e-5)
            for i in range(1827)]
    initial = wing.summarize(rows)["NIFTY"]
    assert initial["test_years"][2024]["training_sessions"] == 730
    assert initial["positive_divergence_only"]["sessions"] == 1096
    rows[-1]["next_30m_rv"] = 1
    assert initial == wing.summarize(rows)["NIFTY"]
    rows[-2]["next_30m_rv"] = 1
    assert initial["test_years"][2024] == wing.summarize(rows)["NIFTY"]["test_years"][2024]
