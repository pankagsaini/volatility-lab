"""Compute dated prior-close risk inputs outside the minute collector."""
from volatility_lab.core.conventions import TRADING_SESSIONS_PER_YEAR
from bisect import bisect_left, bisect_right
from datetime import date, timedelta
import math
from statistics import stdev


def prior_close_metrics(frame, session):
    """Use the same trailing 100 calendar days and sample variance as legacy snapshots."""
    if frame is None:
        return {}
    start = (session - timedelta(days=100)).isoformat()
    frame = frame.loc[(frame.Date >= start) & (frame.Date < session.isoformat())].sort_values("Date")
    if len(frame) < 31 or frame.Date.duplicated().any():
        return {}
    last = frame.Date.iloc[-1]
    if last < (session - timedelta(days=5)).isoformat():
        return {}
    closes = [float(value) for value in frame.Close]
    if any(not math.isfinite(value) or value <= 0 for value in closes):
        return {}
    returns = [math.log(b / a) for a, b in zip(closes, closes[1:])]
    return _metrics(last, closes[-1], returns)


def closing_risk_history(frame, start, through):
    """Yield metrics at each close of a verified, chronologically sorted candle bundle."""
    yield from closing_risk_series(frame.Date.tolist(), frame.Close.tolist(), start, through)


def closing_risk_series(days, closes, start, through):
    """Calculate closing risk from chronological session dates and closes."""
    stop = bisect_right(days, through)
    closes = closes[:stop]
    returns = [math.log(b / a) for a, b in zip(closes, closes[1:])]
    first = 0
    for end in range(bisect_left(days, start), stop):
        day = days[end]
        # The single-session calculation for tomorrow includes today and the preceding 99 days.
        cutoff = (date.fromisoformat(day) - timedelta(days=99)).isoformat()
        first = bisect_left(days, cutoff, first, end + 1)
        if end - first >= 30:
            yield day, _metrics(day, closes[end], returns[first:end])


def _metrics(last, close, returns):
    variance = returns[0] ** 2
    for value in returns[1:]:
        variance = 0.94 * variance + 0.06 * value ** 2
    scale = math.sqrt(TRADING_SESSIONS_PER_YEAR) * 100
    return {
        "as_of": last, "units": "annualized_percent", "close": close,
        "source": "Lab daily close history", "ewma": math.sqrt(variance) * scale,
        **{f"hv{n}": stdev(returns[-n:]) * scale for n in (10, 20, 30)},
    }
