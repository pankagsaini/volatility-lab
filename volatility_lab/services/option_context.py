"""Read-only recorded contract IV and comparable daily spot-ATM surfaces."""
import os
import sqlite3
import json
from contextlib import closing
from datetime import date, timedelta
import pandas as pd
from pathlib import Path
from history_policy import compatible
from volatility_lab.core.market_calendar import is_trading_day
from volatility_lab.pricing.pricing_policy import number
from volatility_lab.research.surface_norms import history_norms as history_norms, prior_surface_context as prior_surface_context
from volatility_lab.storage.snapshot_history import exclude_modeled_daily

def recorded_context(path,symbol,config,max_iv=150.0):
    if isinstance(config, dict):
        max_iv = float(config.get('max_iv', max_iv))
    if not Path(path).is_file():
        return pd.DataFrame()
    with closing(sqlite3.connect(Path(path).resolve().as_uri() + '?mode=ro', uri=True, timeout=15)) as con:
        if not con.execute("SELECT 1 FROM sqlite_master WHERE name='expiry_observations'").fetchone():
            return pd.DataFrame()
        frame=pd.read_sql_query("SELECT rowid AS Revision,date AS Date,expiry AS Expiry,iv AS IV,spread AS Spread,source AS Source,config AS Config FROM expiry_observations WHERE symbol=? AND source='Upstox supplied IV (Google Cloud)'",con,params=[symbol],parse_dates=['Date'])
        frame=exclude_modeled_daily(frame,con,symbol)
    if frame.empty:return frame

    valid = frame[pd.to_numeric(frame.IV, errors='coerce').gt(0) & pd.to_numeric(frame.IV, errors='coerce').le(max_iv)].copy()
    expiry_dates = pd.to_datetime(valid.Expiry)
    frame = valid[expiry_dates >= valid.Date].copy()
    frame['Unexpired'] = pd.to_datetime(frame.Expiry) > frame.Date

    frame['Current']=frame.Config.eq(config)
    frame=frame.sort_values(['Date','Unexpired','Expiry','Current','Revision'],ascending=[True,False,True,False,False]).drop_duplicates('Date').sort_values('Date')
    frame=frame.drop(columns='Unexpired')
    families={value:min(compatible(path,value)) for value in frame.Config.unique()}
    frame['Series']=frame.Expiry+' | '+frame.Config.map(families)+' | '+frame.Source
    frame['Source']=frame.Source+' · expiry '+frame.Expiry+' · '+frame.Config.where(~frame.Current,'current settings')
    return frame.reset_index(drop=True)


def transition_context(path,symbol,config):
    """Return broker-observed IV only; derived estimates stay out of live charts."""
    return recorded_context(path,symbol,config)


# Archived cash-index **close dates** used solely for historical realized volatility.
# NSE Capital Market annual notices, including the Muhurat sessions (04-Nov-2021,
# 24-Oct-2022) on which index closes were published despite the daytime closure.
# https://archives.nseindia.com/content/circulars/CMTR46623.pdf
# https://archives.nseindia.com/content/circulars/CMTR50560.pdf
_INDEX_CLOSE_HOLIDAYS = {
    2021: {(1, 26), (3, 11), (3, 29), (4, 2), (4, 14), (4, 21), (5, 13),
           (7, 21), (8, 19), (9, 10), (10, 15), (11, 5), (11, 19)},
    2022: {(1, 26), (3, 1), (3, 18), (4, 14), (4, 15), (5, 3), (8, 9),
           (8, 15), (8, 31), (10, 5), (10, 26), (11, 8)},
}


def _index_close_session(day):
    if day.year in _INDEX_CLOSE_HOLIDAYS:
        return day.weekday() < 5 and (day.month, day.day) not in _INDEX_CLOSE_HOLIDAYS[day.year]
    return is_trading_day(day, include_special=True)


def _previous_index_close(day):
    prior = day - timedelta(days=1)
    while not _index_close_session(prior):
        prior -= timedelta(days=1)
    return prior


def enrich_daily_context(symbol, root, rows):
    """Attach IV minus prior HV30 (annualized percentage points) to each mark.

    Use 30 returns over 31 consecutive verified exchange closes. The index
    history and the calendar each bound the available comparisons.
    """
    from volatility_lab.core.vol_lib import rolling_rv_suite

    rows = [dict(row, vrp_pp=None, hv30_pct=None, hv30_through=None) for row in rows]
    path = Path(root) / f'{symbol.lower()}_one_year.csv'
    if not rows or not path.is_file():
        return rows
    try:
        hv30 = 100 * rolling_rv_suite(pd.read_csv(path), window=30)['close_to_close_rv']
    except (OSError, ValueError, TypeError, KeyError):
        return rows
    closes = {}
    previous = None
    consecutive = 0
    for day, value in zip(hv30.index.date, hv30):
        try:
            expected = _previous_index_close(day)
            if not _index_close_session(day):
                raise ValueError('Unexpected index session')
        except ValueError:
            previous, consecutive = None, 0
            continue
        consecutive = consecutive + 1 if expected == previous else 1
        previous = day
        hv = number(value)
        if consecutive >= 31 and hv is not None:
            closes[day] = hv

    for row in rows:
        if row.get('symbol') != symbol:
            continue
        try:
            day = date.fromisoformat(row['date'])
            if not _index_close_session(day):
                continue
            previous = _previous_index_close(day)
        except (KeyError, TypeError, ValueError):
            continue
        iv = number(row.get('atm_iv_pct'))
        if iv is not None and previous in closes:
            row.update(vrp_pp=iv - closes[previous], hv30_pct=closes[previous], hv30_through=previous.isoformat())
    return rows


def load_daily_context(symbol, root, *, cycle=None, db_path=None, calibration_path=None, start=None, end=None):
    """Load optional local broker history without any broker or Drive requests."""
    if not db_path and not os.environ.get('VOLAB_BROKER_HISTORY_DB'):
        return []
    from volatility_lab.storage.unified_history import daily_surface

    rows = daily_surface(symbol, cycle=cycle, db_path=db_path, calibration_path=calibration_path, start=start, end=end)
    return enrich_daily_context(symbol, root, rows)


def recorded_forecast_context(root, current, as_of):
    """Read the latest released close comparison for the requested contract."""
    from volatility_lab.research.surface_norms import close_forecast_norms
    from volatility_lab.pricing.pricing_policy import timestamp

    cutoff = timestamp(as_of)
    mark = timestamp(current.get('As of'))
    if not cutoff or not mark or not current.get('Instrument') or not current.get('Expiry'):
        return {}
    records = [current]
    path = Path(root) / 'monitor.sqlite'
    if path.is_file():
        with closing(sqlite3.connect(path.resolve().as_uri() + '?mode=ro', uri=True, timeout=15)) as con:
            if con.execute("SELECT 1 FROM sqlite_master WHERE name='close_forecasts'").fetchone():
                rows = con.execute('SELECT payload FROM close_forecasts WHERE symbol=? ORDER BY origin DESC',
                                   (current['Instrument'],))
                records.extend(json.loads(payload) for (payload,) in rows)
            if close_forecast_norms((), current, cutoff) and con.execute(
                "SELECT 1 FROM sqlite_master WHERE name='intraday_observations'"
            ).fetchone():
                rows = con.execute("SELECT payload FROM intraday_observations WHERE symbol=? AND payload LIKE ?",
                                   (current['Instrument'], '%GARCH available at%'))
                for (payload,) in rows:
                    try:
                        row = json.loads(payload)
                    except (TypeError, ValueError):
                        continue
                    if isinstance(row, dict):
                        records.append(row)
    # Models can be released independently for the same observed chain.
    by_quote = {}
    for record in records:
        if record.get('Expiry') != current['Expiry'] or record.get('Config') != current.get('Config'):
            continue
        observed = timestamp(record.get('As of'))
        if not observed or observed > mark:
            continue
        key = (observed, record.get('Retrieved at'), record.get('Source'), record.get('IV'))
        by_quote.setdefault(key, {}).update(record)
    for key in sorted(by_quote, key=lambda k: k[0], reverse=True):
        row = by_quote[key]
        if close_forecast_norms((), row, cutoff):
            return {'as_of': cutoff.isoformat(), 'quote_as_of': row['As of'], 'quote_received_at': row['Retrieved at'],
                    'expiry': row['Expiry'], 'source': 'upstox_live', 'norms': close_forecast_norms(records, row, cutoff)}
    return {}
