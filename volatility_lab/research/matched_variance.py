"""Offline matched-horizon variance audit. No trading or production calls."""
import numpy as np
import pandas as pd

from volatility_lab.core.conventions import TRADING_SESSIONS_PER_YEAR
from volatility_lab.core.vol_lib import validate_ohlc
from volatility_lab.forecasting.egarch import TRAINING_RETURNS, fit_egarch
from volatility_lab.forecasting.expiry_forecast import _completed_history, _training_receipt, sessions
from volatility_lab.forecasting.forecast import HORIZON_CAP, fit_garch


def predict(training, horizons):
    """Fit every conditional model on precisely the same completed return vector."""
    horizons = tuple(horizons)
    if (not horizons or any(type(h) is not int or not 1 <= h <= HORIZON_CAP for h in horizons)
            or len(set(horizons)) != len(horizons)):
        raise ValueError("Invalid sessions")
    frame = validate_ohlc(training)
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
    """Use the exchange clock to count sessions. No interpolation of a missing close."""
    data = validate_ohlc(frame)
    start = pd.Timestamp(origin).date()
    ends = [pd.Timestamp(d).date() for d in targets]
    if not ends or len(ends) != len(set(ends)) or start not in data.index.date:
        raise ValueError("Invalid evaluation dates")
    dates = sessions(start, max(ends))
    if not dates or start != dates[0] or any(e not in dates[1:] for e in ends):
        raise ValueError("Require dated future sessions")
    horizons = [dates.index(d) for d in ends]
    future = data.loc[str(start):str(max(ends))]
    if list(future.index.date) != dates:
        raise ValueError("Missing evaluation session")
    training = data.loc[:str(start)].tail(TRAINING_RETURNS + 1).copy()
    result = predictor(training, horizons)
    if result["through"] != str(start) or result["Training SHA256"] != _training_receipt(training)["Training SHA256"]:
        raise ValueError("Training receipt mismatch")
    squares = np.diff(np.log(future.Close.to_numpy())) ** 2
    scores = {}
    for h, target in zip(horizons, ends):
        y = float(squares[:h].mean())
        scores[h] = dict(target=str(target), realized=y, qlike={
            k: float(np.log(v) + y/v) for k, v in result["forecasts"][h].items()})
    return {**result, "scores": scores}
