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
