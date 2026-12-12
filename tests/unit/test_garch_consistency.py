"""Regression checks for unit-persistence GARCH and dated close forecast reuse."""

from copy import deepcopy
from datetime import timedelta
from unittest.mock import MagicMock

import arch
import numpy as np
import pandas as pd
import pytest

from scripts import close_surface_history as close
from volatility_lab.forecasting import forecast


@pytest.mark.parametrize("persistence,eligible", [
    (np.nextafter(1., 0.), False),
    (1., False),
    (np.nextafter(1., np.inf), False),
    (1. - 1e-8, False),
    (1. - 2e-8, True),
    (0.9997354003584755, True),  # BANKNIFTY 3 December, genuinely below one
    (0.9869768393976585, True),
])
def test_persistence_boundary(monkeypatch, persistence, eligible):
    fit = MagicMock(convergence_flag=0, nobs=4, loglikelihood=-2., aic=10., bic=12.)
    fit.params = {"omega": .1, "alpha[1]": .125, "beta[1]": persistence - .125}
    fit.conditional_volatility = np.ones(4)
    fit.forecast.return_value.variance = pd.DataFrame([[1.] * forecast.HORIZON_CAP])
    model = MagicMock()
    model.fit.return_value = fit
    monkeypatch.setattr(arch, "arch_model", lambda *a, **kw: model)
    args = (str(persistence), np.ones(4).tobytes(), 4)
    if eligible:
        result = forecast._cached_garch_mle(*args)
        assert result["params"] == fit.params
    else:
        with pytest.raises(ValueError, match="persistence"):
            forecast._cached_garch_mle(*args)


@pytest.mark.parametrize("symbol", ["NIFTY", "BANKNIFTY", "SENSEX", "FINNIFTY", "MIDCPNIFTY"])
def test_forecast_reuse_preserves_dates_and_rejects_pre_fix_or_mismatched_fits(monkeypatch, symbol):
    day = "2026-12-11"
    origin = close.session_window(day)[1]
    quote = (origin + timedelta(seconds=10)).isoformat()
    release = origin + timedelta(hours=1)
    obs = dict(Instrument=symbol, IV=14., Expiry="2026-12-29", AvailableAt=quote,
               **{"As of": quote, "Retrieved at": quote, "ATM strike": 25000})
    frame = pd.DataFrame({"Date": [day, "2026-12-14"], "Close": [25000, 26000]})
    calls = []

    def garch(data, expiry, at):
        calls.append(symbol)
        assert data.Date.tolist() == [day]
        return {"GARCH expiry RV": 13.5, "Version": close.VERSION, "Expiry": expiry,
                "Training through": day, "As of": at.isoformat()}

    def egarch(data, expiry, at):
        return {"EGARCH expiry RV": 12., "Version": close.TERM_VERSION, "Expiry": expiry,
                "Training through": day, "As of": at.isoformat()}

    monkeypatch.setattr(close, "expiry_forecast", garch)
    monkeypatch.setattr(close, "term_structure_forecast", egarch)

    def run(prior=None, at=release):
        return close.reconstruct_close_history(
            [(symbol, obs)], {symbol: frame}, previous=prior, clock=lambda: at,
            training_limit=751 if symbol not in ("NIFTY", "BANKNIFTY") else None)

    first = run()
    history = first[symbol]["history"]
    later = release + timedelta(hours=1)
    assert run(first, later)[symbol]["history"] == history
    assert calls == [symbol]

    for field, replacement in [("version", "expiry-v6-session-close-garch265"),
                               ("origin", quote), ("forecast_pct", 0.),
                               ("available_at", origin.isoformat()),
                               ("available_at", (later + timedelta(seconds=1)).isoformat())]:
        prior = deepcopy(first)
        prior[symbol]["history"][0]["models"]["GARCH"][field] = replacement
        calls.clear()
        assert run(prior, later)[symbol]["history"][0]["models"]["GARCH"]["available_at"] == later.isoformat()
        assert calls == [symbol]
    for field in ("training_sha256", "expiry", "calendar_revision"):
        prior = deepcopy(first)
        target = prior[symbol] if field == "calendar_revision" else prior[symbol]["history"][0]
        target[field] = "changed"
        calls.clear()
        run(prior, later)
        assert calls == [symbol]

    old_term = deepcopy(first)
    old_term[symbol]["history"][0]["models"]["EGARCH"]["version"] = "term-v4-listed-expiry-estimates"
    calls.clear()
    rebuilt = run(old_term, later)[symbol]["history"][0]["models"]
    assert not calls
    assert rebuilt["GARCH"] == history[0]["models"]["GARCH"]
    assert rebuilt["EGARCH"]["version"] == close.TERM_VERSION
    assert rebuilt["EGARCH"]["available_at"] == later.isoformat()
    assert run(run(old_term, later), later)[symbol]["history"][0]["models"] == rebuilt

    legacy = deepcopy(first)
    legacy[symbol]["history"][0]["models"]["GARCH"]["version"] = "expiry-v6-session-close-garch265"
    monkeypatch.setattr(close, "expiry_forecast", lambda *args: {"GARCH status": forecast.GARCH_BOUNDARY})
    withheld = run(legacy, later)[symbol]["history"][0]
    assert withheld["garch_status"] == forecast.GARCH_BOUNDARY
    assert "GARCH" not in withheld["models"]
    assert withheld["models"]["EGARCH"] == history[0]["models"]["EGARCH"]
