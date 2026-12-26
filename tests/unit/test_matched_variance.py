import numpy as np
import pandas as pd
import pytest

from volatility_lab.research import matched_variance as m


def sample():
    dates = m.sessions("2023-01-01", "2026-10-01")[-760:]
    p = 100 + np.cos(np.arange(760) / 7)
    return pd.DataFrame(dict(Date=pd.to_datetime(dates), Open=p, High=p+1, Low=p-1, Close=p))


def test_training_vector_identical_and_future_invisible(monkeypatch):
    df = sample()
    seen = []

    def garch(frame, horizons):
        seen.append(frame.Close.copy())
        return (pd.DataFrame({"Sessions": horizons, "GARCH forecast %": [12, 15]}),
                {"observations": 750, "converged": True}, None, None)

    def egarch(frame):
        seen.append(frame.Close.copy())
        return np.arange(1, 6) * 1e-5, "Ready", 750

    monkeypatch.setattr(m, "fit_garch", garch)
    monkeypatch.setattr(m, "fit_egarch", egarch)
    origin, targets = df.Date[754], df.Date[[755, 759]]
    a = m.score_origin(df, origin, targets)
    df.loc[759, ["Open", "High", "Low", "Close"]] *= 2
    b = m.score_origin(df, origin, targets)
    assert a["returns"] == 750
    assert all(s.equals(seen[0]) and s.index[-1] == origin for s in seen)
    assert a["Training SHA256"] == b["Training SHA256"]
    assert a["forecasts"] == b["forecasts"]
    assert a["forecasts"][5]["EGARCH"] == pytest.approx(3e-5)
    assert a["forecasts"][1]["GARCH"] == pytest.approx(.12 ** 2 / 245)
    assert a["scores"][1] == b["scores"][1]
    assert a["scores"][5]["realized"] != b["scores"][5]["realized"]


def test_reject_truncated_training_and_incomplete_targets():
    df = sample()
    for bad in (df.drop(20), df.drop(757), df.iloc[:759], df.iloc[9:]):
        with pytest.raises(ValueError):
            m.score_origin(bad, df.Date[754], [df.Date[759]])
    for targets in ([df.Date[754]], [df.Date[755]]*2, [pd.Timestamp("2027-01-25")]):
        with pytest.raises(ValueError):
            m.score_origin(df, df.Date[754], targets)


def test_calendar_at_origin_precedes_horizon_and_realized_dates():
    target = "2027-01-27"
    dates = m.sessions("2023-01-01", target)
    p = 100 + np.cos(np.arange(len(dates)) / 7)
    df = pd.DataFrame(dict(Date=pd.to_datetime(dates), Open=p, High=p+1, Low=p-1, Close=p))
    seen = []

    def predictor(frame, horizons):
        seen.append(horizons)
        return dict(through=str(frame.index[-1].date()), **m._training_receipt(frame),
                    returns=750, forecasts={h: dict(EGARCH=.01, GARCH=.01, HV30=.01) for h in horizons})

    # Both circulars are dated the 22nd, with no time of publication.
    for targets in ([target], ["2026-12-24", target]):
        with pytest.raises(ValueError, match="calendar unavailable at forecast origin"):
            m.score_origin(df, "2026-12-22", targets, predictor)
    assert not seen
    result = m.score_origin(df, "2026-12-23", [target, "2026-12-24"], predictor)
    assert seen == [[23, 1]]
    assert result["calendar"] == dict(as_of="2026-12-23", sourced_through_year=2027,
                                      revision=m.CALENDAR_REVISION)
    assert result["scores"][1]["realized_dates"] == ["2026-12-24"]
    score = result["scores"][23]
    assert score["target"] == target
    assert score["realized_dates"] == list(df.Date.dt.strftime("%Y-%m-%d").tail(23))
    assert "2027-01-26" not in score["realized_dates"]


def test_intraday_cutoff_cannot_consume_the_same_evening_close():
    df = sample()
    origin, end = df.Date[754], df.Date[755]
    for start, target in ((origin + pd.Timedelta(hours=10), end), (origin, end + pd.Timedelta(hours=12))):
        with pytest.raises(ValueError, match="session date"):
            m.score_origin(df, start, [target])
    df.loc[754, "Date"] += pd.Timedelta(hours=9)
    with pytest.raises(ValueError, match="Intraday"):
        m.score_origin(df, origin, [end])


@pytest.mark.parametrize("case", ["mutation", "missing", "nonfinite", "horizon", "short"])
def test_reject_unmatched_scores(case):
    df = sample()

    def broken(frame, horizons):
        values = dict(EGARCH=.01, GARCH=.01, HV30=.01)
        if case == "mutation":
            frame.iloc[-1, frame.columns.get_loc("Close")] *= 2
        elif case == "missing":
            del values["GARCH"]
        elif case == "nonfinite":
            values["HV30"] = float("nan")
        return dict(through=str(frame.index[-1].date()), **m._training_receipt(frame),
                    returns=749 if case == "short" else 750, forecasts={2 if case == "horizon" else 1: values})

    with pytest.raises(ValueError):
        m.score_origin(df, df.Date[754], [df.Date[755]], predictor=broken)
