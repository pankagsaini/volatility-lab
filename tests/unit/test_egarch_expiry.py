"""EGARCH horizon aggregation, availability and model identity regressions."""
from pathlib import Path
import warnings

import numpy as np
import pandas as pd
import pytest
from arch import arch_model
from arch.utility.exceptions import PerformanceWarning

from volatility_lab.forecasting import egarch
from volatility_lab.forecasting.expiry_forecast import term_structure_forecast, sessions


def history():
    path = Path(__file__).parents[2] / 'volatility_lab/data/nifty_one_year.csv'
    return pd.read_csv(path).query('Date <= "2026-11-11"').tail(751)


def reference_fit(returns):
    # arch uses the same likelihood via its Python backend on machines without
    # the native extension or numba. Require the Lab to report that condition.
    with warnings.catch_warnings(record=True) as caught:
        warnings.filterwarnings("always", message="numba is not available.*", category=PerformanceWarning)
        model = arch_model(returns, mean="Zero", vol="EGARCH", p=1, o=1, q=1,
                           dist="normal", rescale=False).fit(disp="off", options={"maxiter": 2000})
    assert all(w.category is PerformanceWarning and str(w.message).startswith("numba is not available")
               for w in caught)
    assert model.convergence_flag == 0
    return model, "PerformanceWarning" if caught else "Ready"


def test_actual_egarch_one_step_matches_analytic_and_seed_repeats(monkeypatch):
    monkeypatch.setattr(egarch, 'HORIZON_CAP', 20)
    egarch._fit.cache_clear()
    frame = history()
    variance, status, count = egarch.fit_egarch(frame)
    returns = 100 * np.log(frame.Close / frame.Close.shift()).dropna()
    fitted, expected_status = reference_fit(returns)
    with warnings.catch_warnings():
        warnings.filterwarnings("ignore", message="numba is not available.*", category=PerformanceWarning)
        expected = fitted.forecast(horizon=1, reindex=False).variance.iloc[-1, 0] / 10000
    assert count == 750
    assert status == expected_status
    assert variance[0] == pytest.approx(expected)
    assert len(variance) == 20
    assert np.isfinite(variance).all() and (variance > 0).all()
    egarch._fit.cache_clear()
    repeated, _, _ = egarch.fit_egarch(frame)
    np.testing.assert_array_equal(variance, repeated)
    repeated[0] = -1
    cached, _, _ = egarch.fit_egarch(frame)
    np.testing.assert_array_equal(variance, cached)
    egarch._fit.cache_clear()


def test_expiry_averages_variance_and_excludes_future_closes(monkeypatch):
    frame = history()
    future = frame.iloc[-1:].copy()
    future['Date'] = '2026-11-13'
    received = []
    path = np.arange(1, 266, dtype=float) / 10000

    def fit(training):
        received.append(training.index.max().strftime('%Y-%m-%d'))
        return path, 'Ready', 750

    monkeypatch.setattr(egarch, 'fit_egarch', fit)
    result = term_structure_forecast(pd.concat([frame, future]), '2026-11-17',
                                     '2026-11-12T10:00:00+05:30')
    count = len(sessions('2026-11-12', '2026-11-17'))
    assert received == ['2026-11-11']
    assert result['Trading sessions'] == count
    assert result['EGARCH expiry RV'] == pytest.approx(100 * np.sqrt(245 * path[:count].mean()))
    assert result['Comparison ready'] is False
    assert 'GARCH expiry RV' not in result


def test_insufficient_history_withholds_egarch_but_keeps_ewma():
    result = term_structure_forecast(history().tail(300), '2026-11-17',
                                     '2026-11-11T16:15:00+05:30')
    assert np.isnan(result['EGARCH expiry RV'])
    assert '500' in result['EGARCH status']
    assert result['Comparison ready'] is False
    assert result['EWMA expiry RV'] > 0


def test_expiry_day_requires_remaining_session_model():
    with pytest.raises(ValueError, match='expiry-day'):
        term_structure_forecast(history(), '2026-11-17', '2026-11-17T10:00:00+05:30')


def test_ewma_expiry_variance_scales_with_sessions_using_one_year(monkeypatch):
    monkeypatch.setattr(egarch, 'fit_egarch', lambda data: (np.full(265, .0001), 'Ready', 750))
    frame = history()
    near = term_structure_forecast(frame, '2026-11-17', '2026-11-11T16:15:00+05:30')
    far = term_structure_forecast(frame, '2026-12-15', '2026-11-11T16:15:00+05:30')
    ratio = far['Trading sessions'] / near['Trading sessions']
    assert ratio > 1
    assert far['EWMA expiry RV'] == pytest.approx(near['EWMA expiry RV'])
    assert far['EWMA total variance'] == pytest.approx(near['EWMA total variance'] * ratio)
    assert far['EWMA horizon volatility'] == pytest.approx(near['EWMA horizon volatility'] * np.sqrt(ratio))
    assert near['EWMA training returns'] == 247
    # Older observations can affect EGARCH while remaining outside EWMA's window.
    old = frame.Date <= '2025-11-11'
    frame.loc[old, ['Open', 'High', 'Low', 'Close']] *= 2
    changed = term_structure_forecast(frame, '2026-11-17', '2026-11-11T16:15:00+05:30')
    assert changed['EWMA total variance'] == near['EWMA total variance']


def test_estimated_horizon_counts_verified_days_then_weekdays_only():
    from volatility_lab.forecasting.expiry_forecast import estimated_session_count
    # Dec 24 and 27–31 trade in 2027. Jan 3 and 4, 2028 are provisional.
    assert estimated_session_count('2027-12-23', '2028-01-04') == 8
    with pytest.raises(ValueError, match='unsourced'):
        estimated_session_count('2026-12-24', '2027-01-05')


@pytest.mark.parametrize("horizon", [1, 7, 265])
def test_project_matches_seeded_arch_simulation(horizon):
    frame = history()
    returns = 100 * np.log(frame.Close / frame.Close.shift()).dropna().to_numpy()
    fitted, _ = reference_fit(returns)
    draws = np.random.default_rng(egarch.SEED).standard_normal((512, horizon))
    original = draws.copy()
    with warnings.catch_warnings():
        warnings.filterwarnings("ignore", message="numba is not available.*", category=PerformanceWarning)
        expected = fitted.forecast(horizon=horizon, method="simulation", simulations=len(draws),
                                   rng=np.random.default_rng(egarch.SEED).standard_normal,
                                   reindex=False).variance.iloc[-1].to_numpy() / 10000
    actual = egarch._project(fitted, draws)
    np.testing.assert_allclose(actual, expected, atol=1e-15, rtol=1e-12)
    np.testing.assert_array_equal(draws, original)
    # The last draw would only affect a forecast beyond the requested horizon.
    draws[:, -1] = 100.
    np.testing.assert_array_equal(actual, egarch._project(fitted, draws))


def test_projection_asymmetry_and_variance_before_annualization():
    from types import SimpleNamespace

    p = {"omega": -.2, "alpha[1]": .13, "gamma[1]": -.25, "beta[1]": .999999}
    fitted = SimpleNamespace(params=p, conditional_volatility=[2.], resid=[-3.])
    draws = np.array([[1., 0.], [-2., 0.]])
    center = np.sqrt(2 / np.pi)
    first = -.2 + .13*(1.5-center) + .375 + .999999*np.log(4)
    next_log = -.2 + .13*(abs(draws[:, 0])-center) - .25*draws[:, 0] + .999999*first
    expected = np.array([np.exp(first), np.exp(next_log).mean()]) / 10000
    np.testing.assert_allclose(egarch._project(fitted, draws), expected, rtol=1e-14)


@pytest.mark.parametrize("change,reason", [
    ({"convergence_flag": 1}, "converge"),
    ({"beta": 1.}, "stability"),
    ({"beta": -1e-5}, "stability"),
    ({"sigma": 0.}, "final state"),
    ({"sigma": np.nan}, "final state"),
    ({"residual": np.inf}, "final state"),
    ({"omega": 1000.}, "invalid variance"),
    ({"omega": -1000.}, "invalid variance"),
])
def test_invalid_projection_is_withheld(monkeypatch, change, reason):
    from types import SimpleNamespace

    fake = SimpleNamespace(convergence_flag=change.get("convergence_flag", 0),
                           params=pd.Series({"omega": change.get("omega", .1), "alpha[1]": .1,
                                             "gamma[1]": -.2, "beta[1]": change.get("beta", .97)}),
                           conditional_volatility=[change.get("sigma", 1.)],
                           resid=[change.get("residual", .2)])
    monkeypatch.setattr(egarch, "arch_model", lambda *a, **kw: SimpleNamespace(fit=lambda **kw: fake))
    monkeypatch.setattr(egarch, "SIMULATIONS", 8)
    egarch._fit.cache_clear()
    with pytest.raises(ValueError, match=reason):
        egarch._fit(np.arange(500, dtype=float).tobytes())
    assert not egarch._fit.cache_info().currsize
