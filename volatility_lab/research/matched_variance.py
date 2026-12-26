"""Offline matched-horizon variance audit. No trading or production calls."""
import numpy as np
import pandas as pd

from volatility_lab.core.conventions import TRADING_SESSIONS_PER_YEAR
from volatility_lab.core.market_calendar import CALENDAR_REVISION, sourced_year_at
from volatility_lab.core.vol_lib import validate_ohlc
from volatility_lab.forecasting.egarch import TRAINING_RETURNS, fit_egarch
from volatility_lab.forecasting.expiry_forecast import _completed_history, _training_receipt, sessions
from volatility_lab.forecasting.forecast import HORIZON_CAP, fit_garch


def _session_date(value):
    """A date means a completed session. Intraday timestamps have no such guarantee."""
    stamp = pd.Timestamp(value)
    if pd.isna(stamp) or stamp.tz is not None or stamp != stamp.normalize():
        raise ValueError("Require a session date without an intraday clock")
    return stamp.date()


def _daily(frame):
    data = validate_ohlc(frame)
    if data.index.tz is not None or not data.index.equals(data.index.normalize()):
        raise ValueError("Intraday observations cannot supply a daily close")
    return data


def predict(training, horizons):
    """Fit every conditional model on precisely the same completed return vector."""
    horizons = tuple(horizons)
    if (not horizons or any(type(h) is not int or not 1 <= h <= HORIZON_CAP for h in horizons)
            or len(set(horizons)) != len(horizons)):
        raise ValueError("Invalid sessions")
    frame = _daily(training)
    if len(frame) != TRAINING_RETURNS + 1:
        raise ValueError("Require the entire matched window")
    frame = _completed_history(frame, frame.index[-1].date())
    g, diag, _, _ = fit_garch(frame, horizons)
    e, status, n = fit_egarch(frame)
    if not diag["converged"] or diag["observations"] != n or n != TRAINING_RETURNS:
        raise ValueError("Unmatched or unconverged fits")
    if len(e) < max(horizons) or len(g) != len(horizons) or set(g.Sessions) != set(horizons):
        raise ValueError("Forecast path mismatch")
    g = g.set_index("Sessions")
    hv = np.log(frame.Close).diff().tail(30).var(ddof=1)
    result = {}
    for h in horizons:
        values = dict(EGARCH=float(np.mean(e[:h])),
                      GARCH=float((g.at[h, "GARCH forecast %"] / 100) ** 2 / TRADING_SESSIONS_PER_YEAR),
                      HV30=float(hv))
        if not all(np.isfinite(v) and v > 0 for v in values.values()):
            raise ValueError("Invalid conditional variance")
        result[h] = values
    return dict(through=str(frame.index[-1].date()), **_training_receipt(frame),
                returns=n, egarch_status=status, forecasts=result)


def score_origin(frame, origin, targets, predictor=predict):
    """Score only targets with a sourced session count at the origin close."""
    data = _daily(frame)
    start = _session_date(origin)
    ends = [_session_date(d) for d in targets]
    if not ends or len(ends) != len(set(ends)) or start not in data.index.date:
        raise ValueError("Invalid evaluation dates")
    # The later evaluation tape must never reveal a holiday to the predictor.
    # This matched study has no estimated-horizon cohort.
    sourced_year = sourced_year_at(start)
    if max(ends).year > sourced_year:
        raise ValueError("Target calendar unavailable at forecast origin")
    dates = sessions(start, max(ends))
    if not dates or start != dates[0] or any(e not in dates[1:] for e in ends):
        raise ValueError("Require dated future sessions")
    horizons = [dates.index(d) for d in ends]
    future = data.loc[str(start):str(max(ends))]
    realized_dates = list(future.index.date)
    if realized_dates != dates:
        raise ValueError("Missing evaluation session")
    training = data.loc[:str(start)].tail(TRAINING_RETURNS + 1).copy()
    if len(training) != TRAINING_RETURNS + 1:
        raise ValueError("Require the entire matched window")
    training = _completed_history(training, start)
    expected = _training_receipt(training)
    result = predictor(training, horizons.copy())
    if (result["through"] != str(start) or result["returns"] != TRAINING_RETURNS or
            any(result.get(k) != v for k, v in expected.items())):
        raise ValueError("Training receipt mismatch")
    if set(result["forecasts"]) != set(horizons):
        raise ValueError("Unmatched forecast horizons")
    for values in result["forecasts"].values():
        if set(values) != {"EGARCH", "GARCH", "HV30"} or not all(
                not isinstance(v, bool) and np.isfinite(v) and v > 0 for v in values.values()):
            raise ValueError("Unmatched model scores")
    squares = np.diff(np.log(future.Close.to_numpy())) ** 2
    scores = {}
    for h, target in zip(horizons, ends):
        y = float(squares[:h].mean())
        scores[h] = dict(target=str(target), realized_dates=[str(d) for d in realized_dates[1:h+1]],
                         realized=y, qlike={
            k: float(np.log(v) + y/v) for k, v in result["forecasts"][h].items()})
    calendar = dict(as_of=str(start), sourced_through_year=sourced_year, revision=CALENDAR_REVISION)
    return {**result, "calendar": calendar, "scores": scores}
