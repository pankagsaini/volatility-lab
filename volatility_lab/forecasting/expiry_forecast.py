"""Expiry variance matching; consistent trading-session horizon annualization (with fast horizon caching)."""
from volatility_lab.core.conventions import TRADING_SESSIONS_PER_YEAR
from datetime import date, timedelta
from hashlib import sha256
from functools import cached_property, lru_cache
import numpy as np
import pandas as pd
from forecast import HORIZON_CAP, fit_garch
from vol_lib import validate_ohlc, rv_snapshot
try:
    from market_data import IST
except ImportError:
    from zoneinfo import ZoneInfo
    IST = ZoneInfo('Asia/Kolkata')
from market_calendar import MIN_SUPPORTED_YEAR, LAST_SOURCED_HOLIDAY_YEAR, expiry_close, is_trading_day, last_trading_day_on_or_before, session_window

VERSION = 'expiry-v8-aligned-garch'
TERM_VERSION = 'term-v6-aligned-egarch'
ESTIMATED_CALENDAR = 'Estimated weekday horizon'
CALENDAR_SOURCE = 'https://nsearchives.nseindia.com/content/circulars/FAOP71777.pdf'


@lru_cache(maxsize=128)
def _cached_sessions(start_iso: str, end_iso: str, allow_provisional: bool) -> tuple:
    start_d = pd.Timestamp(start_iso).date()
    end_d = pd.Timestamp(end_iso).date()
    if start_d > end_d:
        return ()
    return tuple(day.date() for day in pd.date_range(start_d, end_d)
                 if is_trading_day(day.date(), include_special=True, allow_provisional=allow_provisional))


def sessions(start, end, *, allow_provisional=False):
    start_d = pd.Timestamp(start).date()
    end_d = pd.Timestamp(end).date()
    if start_d > end_d:
        return []
    return list(_cached_sessions(start_d.isoformat(), end_d.isoformat(), allow_provisional))


def estimated_session_count(through, expiry, *, sourced_year=None):
    """Count confirmed sessions first, then Mon–Fri until the listed expiry (inclusive)."""
    start = pd.Timestamp(through).date() + timedelta(days=1)
    end = pd.Timestamp(expiry).date()
    boundary = date(LAST_SOURCED_HOLIDAY_YEAR if sourced_year is None else sourced_year, 12, 31)
    if start > end or end <= boundary:
        raise ValueError('Estimated horizon requires a future unsourced expiry.')
    known = len(sessions(start, min(end, boundary)))
    first = max(start, boundary + timedelta(days=1))
    return known + int(np.busday_count(first, end + timedelta(days=1)))


def _completed_history(frame, cutoff_date):
    data = validate_ohlc(frame)
    cutoff_ts = pd.Timestamp(cutoff_date)
    data = data[data.index <= cutoff_ts]
    if data.empty:
        raise ValueError('No completed candles available at the quote time.')
    last = data.index[-1].date()
    elapsed = sessions(last + timedelta(days=1), cutoff_date)
    if elapsed:
        raise ValueError('Latest completed session is missing; refresh underlying history.')
    from volatility_lab.forecasting.egarch import TRAINING_RETURNS
    window = data.tail(TRAINING_RETURNS + 1)
    if list(window.index.date) != sessions(window.index[0], last):
        raise ValueError('Missing or unexpected completed session in training history.')
    return window


def _training_receipt(history):
    # The first close anchors the first return. Include it in the digest.
    digest = sha256()
    for day, close in history.Close.items():
        digest.update(f'{day.date()} {float(close).hex()}\n'.encode('ascii'))
    return {'Training from': str(history.index[0].date()), 'Training SHA256': digest.hexdigest()}


def _one_year_window(data):
    data = data[data.index > data.index[-1] - pd.DateOffset(years=1)]
    if len(data) < 201:
        raise ValueError('Expiry models need at least 200 completed returns.')
    return data


def _prepare_one_year_slice(frame, cutoff_date):
    data = _one_year_window(_completed_history(frame, cutoff_date))
    return data, data.index[-1].date()


def _get_base_expiry_models(data: pd.DataFrame) -> tuple[float, np.ndarray | None, str]:
    """The GARCH MLE itself is cached on the complete return sequence."""
    ewma_rv_pct = 100 * rv_snapshot(_one_year_window(data))['ewma_next_session_vol']

    garch_vars = None
    garch_status = 'Ready'
    try:
        _, diagnostics, path, _ = fit_garch(data, (HORIZON_CAP,), min_observations=200)
        garch_vars = (path['Daily conditional vol %'].to_numpy(dtype=float) / 100.0) ** 2 / TRADING_SESSIONS_PER_YEAR
        garch_status = '; '.join(diagnostics['warnings']) or 'Ready'
    except (ValueError, RuntimeError, FloatingPointError, ImportError) as error:
        garch_status = str(error)

    return ewma_rv_pct, garch_vars, garch_status


def expiry_forecast(frame, expiry, as_of, iv=None):
    """Condition on completed daily closes only; partial day is a stated approximation."""
    now = pd.Timestamp(as_of)
    if now.tzinfo is None:
        raise ValueError('Quote valuation requires an explicit timezone.')
    now = now.tz_convert(IST).to_pydatetime()
    expiry = pd.Timestamp(expiry).date()
    reason = forecast_restriction(expiry, now)
    if reason:
        raise ValueError(reason)
    end = expiry_close(expiry)
    years = (end - now).total_seconds() / (365 * 86400)
    if years <= 0:
        raise ValueError('Expiry has elapsed at the quote valuation time.')
    cutoff = completed_cutoff(now)
    data = _completed_history(frame, cutoff)
    last = data.index[-1].date()

    dates = sessions(last + timedelta(days=1), expiry)
    if not dates or len(dates) > HORIZON_CAP:
        raise ValueError('Unsupported expiry forecast horizon.')
    # Only a completed-session anchor is eligible. Every later session contributes
    # one daily conditional variance. Elapsed weekends and holidays add no rows.
    total_weights = len(dates)

    ewma_rv_pct, garch_vars, garch_status = _get_base_expiry_models(data)

    result = {
        'Expiry': str(expiry),
        'As of': now.isoformat(),
        'Training through': str(last), 'Training returns': len(data) - 1,
        **_training_receipt(data),
        'DTE': years * 365.0,
        'Trading sessions': len(dates),
        'Session equivalents': total_weights,
        'IV': iv,
        'EWMA expiry RV': ewma_rv_pct,
        'GARCH expiry RV': np.nan,
        'GARCH status': garch_status,
        'Version': VERSION,
        'Calendar status': 'Provisional future holidays' if expiry.year > LAST_SOURCED_HOLIDAY_YEAR else 'Sourced annual calendar',
    }

    if garch_vars is not None and len(garch_vars) >= len(dates):
        variances = garch_vars[:len(dates)]
        mean_session_var = float(np.mean(variances))
        result['GARCH expiry RV'] = float(100.0 * np.sqrt(mean_session_var * TRADING_SESSIONS_PER_YEAR))

    for model in ('GARCH', 'EWMA'):
        # Native broker IV has no attested variance clock.
        result[f'IV - {model}'] = np.nan
    return result


SAME_DAY_STATUS = 'Withheld: expiry-day RV needs a validated remaining-session model.'
FORECAST_FIELDS = ('GARCH expiry RV', 'EWMA expiry RV', 'IV - GARCH', 'IV - EWMA')


def completed_cutoff(stamp):
    window = session_window(stamp.date())
    return stamp.date() if window and stamp >= window[1] else stamp.date() - timedelta(days=1)


def same_day(expiry, as_of):
    stamp = pd.Timestamp(as_of)
    if stamp.tzinfo is None:
        raise ValueError('Quote valuation requires an explicit timezone.')
    return pd.Timestamp(expiry).date() == stamp.tz_convert(IST).date()


def eligible_history(frame):
    """Vectorized read-time quarantine of old same-day or pre-close estimates."""
    out = frame.copy()
    if out.empty or not {'Expiry', 'As of'}.issubset(out):
        return out
    stamps = pd.to_datetime(out['As of'], format='ISO8601', utc=True).dt.tz_convert(IST)
    expiries = pd.to_datetime(out['Expiry']).dt.date
    same_day_mask = stamps.dt.date == expiries
    intraday_mask = (~same_day_mask) & stamps.map(lambda stamp: stamp.year <= LAST_SOURCED_HOLIDAY_YEAR and completed_cutoff(stamp) != stamp.date())
    from volatility_lab.core.market_calendar import sourced_year_at
    provisional = expiries.map(lambda d: d.year) > stamps.map(lambda stamp: sourced_year_at(stamp.date()))
    closed_dates = {day for day in set(expiries[~provisional])
                    if pd.isna(day) or day.year < MIN_SUPPORTED_YEAR or session_window(day) is None}
    closed = expiries.isin(closed_dates)
    mask = same_day_mask | intraday_mask | provisional | closed

    reasons = pd.Series('', index=out.index, dtype=object)
    reasons.loc[intraday_mask] = 'Withheld: expiry RV comparison requires a completed-session snapshot; no validated intraday allocation.'
    reasons.loc[same_day_mask] = SAME_DAY_STATUS
    reasons.loc[closed] = 'Expiry is not a verified trading session.'
    reasons.loc[provisional] = "Withheld: provisional NSE expiry calendar."

    for field in FORECAST_FIELDS:
        if field in out:
            out.loc[mask, field] = np.nan
    for field in ('Forecast status', 'GARCH status'):
        out.loc[mask, field] = reasons.loc[mask]
    return out


def forecast_restriction(expiry, as_of):
    from volatility_lab.core.market_calendar import sourced_year_at

    stamp = pd.Timestamp(as_of)
    if stamp.tzinfo is None:
        raise ValueError('Quote valuation requires an explicit timezone.')
    stamp = stamp.tz_convert(IST)
    if pd.Timestamp(expiry).year > sourced_year_at(stamp.date()):
        return "Withheld: provisional NSE expiry calendar."
    if session_window(expiry) is None:
        return 'Expiry is not a verified trading session.'
    if same_day(expiry, stamp):
        return SAME_DAY_STATUS
    if completed_cutoff(stamp) != stamp.date():
        return 'Withheld: expiry RV comparison requires a completed-session snapshot; no validated intraday allocation.'
    return ''


class TermStructureForecast:
    """Share one index's completed history and model paths across its expiries."""

    def __init__(self, frame, as_of):
        quote = pd.Timestamp(as_of)
        if quote.tzinfo is None:
            raise ValueError('Quote valuation requires an explicit timezone.')
        self.quote = quote.tz_convert(IST)
        self.frame = frame

    @cached_property
    def _training(self):
        history = _completed_history(self.frame, completed_cutoff(self.quote))
        year = _one_year_window(history)
        last = history.index[-1].date()
        expected_prior = last_trading_day_on_or_before(self.quote.date() - timedelta(days=1), include_special=True)
        if last < expected_prior:
            raise ValueError('Latest completed session is missing; refresh underlying history.')
        window = session_window(last)
        if window is None:
            raise ValueError(f'No verified training close for {last}.')
        return history.loc[:pd.Timestamp(last)], year, window[1]

    @cached_property
    def _models(self):
        from volatility_lab.forecasting.egarch import fit_egarch
        history, year, _ = self._training
        try:
            variances, status, observations = fit_egarch(history)
        except (ValueError, RuntimeError, FloatingPointError) as error:
            variances, status, observations = None, str(error), 0
        ewma_daily = rv_snapshot(year)['ewma_next_session_vol'] ** 2 / TRADING_SESSIONS_PER_YEAR
        return variances, status, observations, ewma_daily

    def for_expiry(self, expiry, *, estimate_calendar=False):
        from volatility_lab.core.market_calendar import require_sourced, sourced_year_at
        available = sourced_year_at(self.quote.date())
        estimated = pd.Timestamp(expiry).year > available
        if estimated and not estimate_calendar:
            raise ValueError('Provisional expiry calendar at quote time.')
        if not estimated:
            require_sourced(expiry)
        if not estimated and session_window(expiry) is None:
            raise ValueError("Expiry is not a verified trading session.")
        if same_day(expiry, self.quote):
            raise ValueError(SAME_DAY_STATUS)
        history, year, anchor = self._training
        last = anchor.date()
        count = (estimated_session_count(last, expiry, sourced_year=available) if estimated
                 else len(sessions(last + timedelta(days=1), expiry)))
        if not 0 < count <= HORIZON_CAP:
            raise ValueError('Unsupported expiry forecast horizon.')
        from volatility_lab.forecasting.egarch import SIMULATIONS, SEED
        variances, status, observations, ewma_daily = self._models
        valid = (variances is not None and len(variances) >= count and
                 np.isfinite(variances[:count]).all() and (variances[:count] > 0).all())
        value = float(100 * np.sqrt(TRADING_SESSIONS_PER_YEAR * variances[:count].mean())) if valid else np.nan
        ewma_total = float(ewma_daily * count)
        matched = bool(valid and observations == len(history) - 1 and not estimated
                       and last == self.quote.date() and self.quote >= anchor)
        return {
            'Expiry': str(expiry), 'Training through': str(last),
            **_training_receipt(history),
            'EGARCH expiry RV': value, 'EGARCH status': status,
            'EWMA expiry RV': float(100 * np.sqrt(TRADING_SESSIONS_PER_YEAR * ewma_total / count)),
            'EWMA total variance': ewma_total,
            'EWMA horizon volatility': float(100 * np.sqrt(ewma_total)),
            'EWMA training returns': len(year) - 1,
            'Trading sessions': count, 'Training returns': observations,
            'Model': 'EGARCH(1,1,1) Gaussian', 'Simulations': SIMULATIONS,
            'Simulation seed': SEED, 'Version': TERM_VERSION,
            'Calendar status': ESTIMATED_CALENDAR if estimated else 'Sourced annual calendar',
            'Forecast as of': anchor.isoformat(),
            'Quote as of': self.quote.isoformat(),
            'Comparison ready': matched,
            'Forecast basis': 'Estimated session count' if estimated else ('Unavailable' if not valid else 'Same close' if matched else 'Previous close · reference'),
        }


def term_structure_forecast(frame, expiry, as_of):
    return TermStructureForecast(frame, as_of).for_expiry(expiry)
