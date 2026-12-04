"""As-known-at-entry signal loader and point-in-time filter evaluator (strict AvailableAt <= DecisionTime)."""
from volatility_lab.core.conventions import TRADING_SESSIONS_PER_YEAR
from volatility_lab.runtime.settings import data_dir as runtime_data_dir
from volatility_lab import PACKAGE_ROOT
from bisect import bisect_right
import json
import math
import sqlite3
from contextlib import closing
from pathlib import Path
from volatility_lab.core.market_calendar import session_window
from volatility_lab.pricing.pricing_policy import timestamp
from volatility_lab.services.option_context import load_daily_context, prior_surface_context
from volatility_lab.research.surface_norms import METRICS
import numpy as np
import pandas as pd
try:
    from market_calendar import last_trading_day_on_or_before
except ModuleNotFoundError:
    from .market_calendar import last_trading_day_on_or_before

ROOT = PACKAGE_ROOT
DB = runtime_data_dir() / 'monitor.sqlite'
PATH = DB

_METRIC_ALIASES = {
    'iv_rv_spread': 'IV-RV Spread',
    'IV-RV Spread': 'IV-RV Spread',
    'skew_25d': '25 Delta reversal',
    '25 Delta reversal': '25 Delta reversal',
    'hv30': 'HV30',
    'HV30': 'HV30',
    'iv': 'IV',
    'IV': 'IV',
    'iv_percentile': 'IV Percentile',
    'term_slope': 'Next IV - IV',
    'straddle_vwap': 'Straddle VWAP',
}


class SignalRows(list):
    """Timestamped contract observations plus a separate daily market history."""

    def __init__(self, history):
        super().__init__()
        self.surface_history = history
        self._arrivals = sorted({stamp for row in history if (stamp := timestamp(row.get('available_at')))})
        self._contexts = {}

    def surface_at(self, at):
        key = (at.date(), bisect_right(self._arrivals, at))
        if key not in self._contexts:
            self._contexts[key] = prior_surface_context(self.surface_history, at)
        return self._contexts[key]


def load_signals(symbol, path=None, start=None, end=None, *, history_rows=None):
    p = Path(path or PATH)
    if history_rows is None:
        # Include warm-up sessions before the first requested trading date.
        history_rows = load_daily_context(symbol, p.parent, end=str(end)[:10] if end else None)
    out = SignalRows([r for r in history_rows if r.get('symbol') == symbol])
    # Compute rolling 30-day HV lookup from {symbol}_one_year.csv strictly shifted by 1 session (prior completed close)
    hv_map = {}
    csv_path = p.parent / f'{str(symbol).lower()}_one_year.csv'
    if csv_path.exists():
        try:
            df_c = pd.read_csv(csv_path).sort_values('Date')
            closes = pd.to_numeric(df_c['Close'], errors='coerce')
            ret = np.log(closes / closes.shift(1))
            hv_s = (ret.rolling(30).std(ddof=1) * math.sqrt(TRADING_SESSIONS_PER_YEAR) * 100.0).shift(1)
            for d_val, hv_val in zip(df_c['Date'], hv_s):
                if pd.notna(hv_val) and math.isfinite(float(hv_val)):
                    hv_map[str(d_val)[:10]] = float(hv_val)
        except Exception:
            pass

    if not p.exists():
        return out
    try:
        with closing(sqlite3.connect(p, timeout=15)) as con:
            has_table = con.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='intraday_observations'"
            ).fetchone()
            rows = []
            if has_table:
                if start and end:
                    rows = con.execute(
                        'SELECT expiry, as_of, payload FROM intraday_observations '
                        'WHERE symbol=? AND substr(as_of, 1, 10) >= ? AND substr(as_of, 1, 10) <= ? ORDER BY as_of',
                        (symbol, str(start)[:10], str(end)[:10]),
                    ).fetchall()
                else:
                    rows = con.execute(
                        'SELECT expiry, as_of, payload FROM intraday_observations WHERE symbol=? ORDER BY as_of',
                        (symbol,),
                    ).fetchall()

            for exp, as_of, payload in rows:
                try:
                    r = json.loads(payload)
                except Exception:
                    continue
                if not isinstance(r, dict):
                    continue
                t1 = pd.to_datetime(r.get('As of') or as_of, errors='coerce', utc=True)
                t2 = pd.to_datetime(r.get('Retrieved at') or as_of, errors='coerce', utc=True)
                available = pd.to_datetime(r.get('AvailableAt') or r.get('Available at'), errors='coerce', utc=True)
                if (r.get('AvailableAt') or r.get('Available at')) and pd.isna(available):
                    continue
                if pd.isna(t1) and pd.isna(t2):
                    continue
                t = max(x for x in (t1, t2, available) if not pd.isna(x)).tz_convert('Asia/Kolkata')
                day_key = str(t.date())
                if r.get('HV30') is None and day_key in hv_map:
                    r['HV30'] = hv_map[day_key]
                out.append((str(r.get('Expiry') or exp)[:10], t, r))

            # expiry_observations stores a session date but no AvailableAt timestamp.
            # Do not fabricate a 15:30 availability time; only timestamped snapshots qualify.
    except Exception:
        return out
    out.sort(key=lambda x: x[1])
    return out


def decide(rows, expiry, day, entry, filters, *, evidence=None):
    if not filters:
        return True, 'No signal filter required'
    contract_filters = any(not metric.startswith('prior_') for metric, _, _ in filters)
    if contract_filters and not rows:
        return False, 'Missing signal known before entry'
    exp_str = str(expiry)[:10]
    day_str = str(day)[:10]
    at = pd.Timestamp(day_str + ' ' + str(entry), tz='Asia/Kolkata')
    try:
        previous_session = last_trading_day_on_or_before(
            pd.Timestamp(day_str).date() - pd.Timedelta(days=1), include_special=True
        )
        previous_window = session_window(previous_session)
    except ValueError:
        previous_session = None
        previous_window = None

    # Prefer a same-day observation; otherwise allow only the prior session's EOD record.
    def observation_eligible(raw, arrival):
        observed = pd.to_datetime(raw, errors='coerce', utc=True) if raw else arrival
        if pd.isna(observed):
            return False
        observed = observed.tz_convert('Asia/Kolkata')
        if observed.date().isoformat() == day_str:
            return 0 <= (at - observed).total_seconds() <= 9600
        return previous_window is not None and observed.date() == previous_session and observed >= previous_window[1]

    candidates = [
        (t, r) for exp, t, r in (rows or ())
        if exp == exp_str and t <= at
        and observation_eligible(r.get('As of'), t)
        and (
            (t.date().isoformat() == day_str and 0 <= (at - t).total_seconds() <= 9600)
            or (previous_window is not None and t.date() == previous_session and t >= previous_window[1])
        )
    ]
    if contract_filters and not candidates:
        return False, 'Missing signal known before entry'
    r = max(candidates, key=lambda item: item[0])[1] if candidates else {}
    details = {}
    for metric, low, high in filters:
        if metric.startswith('prior_'):
            context = rows.surface_at(at) if isinstance(rows, SignalRows) else {}
            name, _, horizon = metric.removeprefix('prior_').rpartition('_')
            for statistic in ('rank', 'percentile', 'z_score', 'backwardation_pct'):
                if name.endswith('_' + statistic):
                    break
            else:
                return False, 'Missing ' + metric
            field = name.removesuffix('_' + statistic)
            norm = context.get('norms', {}).get(horizon, {}).get(field, {})
            v = norm.get(statistic) if field in METRICS else None
            details[metric] = {
                **{key: context.get(key) for key in ('date', 'calibration_id')},
                'surface_source': context.get('source'),
                'surface_available_at': context.get('available_at'),
                **{key: norm.get(key) for key in ('available_at', 'n', 'start', 'end', 'source', 'sources', 'calibration_ids', 'status')},
                'metric': field, 'horizon': horizon, 'statistic': statistic, 'value': v,
            }
        else:
            canon = _METRIC_ALIASES.get(metric, metric)
            v = r.get(metric, r.get(canon))
            details[metric] = {"value": v, "minimum": low, "maximum": high,
                               "available_at": max(candidates, key=lambda item: item[0])[0].isoformat()}
        try:
            v = float(v)
        except (TypeError, ValueError):
            return False, 'Missing ' + metric
        if not pd.notna(v) or not math.isfinite(v):
            return False, 'Missing ' + metric
        if metric in details and not metric.startswith("prior_"):
            details[metric]["value"] = v
        if not low <= v <= high:
            return False, metric + ' outside entry range'
    if evidence is not None:
        evidence.update(details)
    return True, 'Signal conditions met'
