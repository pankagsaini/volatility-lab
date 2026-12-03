"""Release dated expiry-model evidence after a verified same-day index close."""
from contextlib import closing
from datetime import timedelta, datetime
import json
import sqlite3

import pandas as pd

from volatility_lab.core.market_calendar import IST, session_window
from volatility_lab.pricing.pricing_policy import number, timestamp
from volatility_lab.storage.snapshot_history import broker_sourced


def close_quote(row, origin):
    """Broker IV has no per-option event timestamp; use its actual chain receipt."""
    receipt = timestamp(row.get('Retrieved at'))
    underlying = timestamp(row.get('As of'))
    spot_receipt = timestamp(row['Index quote received at']) if 'Index quote received at' in row else receipt
    iv = number(row.get('IV'))
    end = origin + timedelta(minutes=1)
    return (broker_sourced(row) and row.get('Capture source') == 'Google Drive'
            and iv is not None and iv > 0 and receipt is not None and origin <= receipt < end
            and underlying is not None and spot_receipt is not None and origin <= underlying <= spot_receipt < end
            and str(row.get('Expiry') or '') > origin.date().isoformat())


def record_close_forecasts(path, symbol, frame, day, candle_receipt, *, clock=None, models=None):
    """Run on the accepted EOD import; old archives never acquire backdated releases."""
    clock = clock or (lambda: datetime.now(IST))
    now = clock()
    if now.date() != day or not path.is_file():
        return
    window = session_window(day)
    receipt = timestamp(candle_receipt)
    if not window or not receipt or not window[1] <= receipt <= now:
        return
    origin = window[1]
    if frame.empty or str(frame['Date'].max())[:10] != day.isoformat():
        return
    if models is None:
        from volatility_lab.forecasting.expiry_forecast import expiry_forecast, term_structure_forecast
        models = (('GARCH', expiry_forecast), ('EGARCH', term_structure_forecast))
    with closing(sqlite3.connect(path, timeout=15)) as con, con:
        if not con.execute("SELECT 1 FROM sqlite_master WHERE name='intraday_observations'").fetchone():
            return
        con.execute('CREATE TABLE IF NOT EXISTS close_forecasts (symbol TEXT,expiry TEXT,config TEXT,'
                    'origin TEXT,model TEXT,payload TEXT,PRIMARY KEY(symbol,expiry,config,origin,model))')
        rows = con.execute('SELECT config,payload FROM intraday_observations WHERE symbol=? AND substr(as_of,1,10)=? '
                           'ORDER BY julianday(as_of) DESC', (symbol, day.isoformat()))
        for config, payload in rows:
            try:
                row = json.loads(payload)
            except (TypeError, ValueError):
                continue
            if not isinstance(row, dict):
                continue
            if row.get('Instrument') != symbol or not close_quote(row, origin):
                continue
            for name, fit in models:
                key = (symbol, row['Expiry'], config, origin.isoformat(), name)
                if con.execute('SELECT 1 FROM close_forecasts WHERE (symbol,expiry,config,origin,model)=(?,?,?,?,?)', key).fetchone():
                    continue
                try:
                    result = fit(frame, row['Expiry'], pd.Timestamp(origin))
                except (ValueError, RuntimeError, FloatingPointError, ImportError):
                    continue
                value = number(result.get(f'{name} expiry RV'))
                as_of = timestamp(result.get('Forecast as of') or result.get('As of'))
                if (value is None or value <= 0 or as_of != origin or result.get('Expiry') != row['Expiry']
                        or result.get('Training through') != day.isoformat()):
                    continue
                released = max(clock(), receipt, timestamp(row['Retrieved at']))
                evidence = {**row, 'Config': config, 'Index candle received at': receipt.isoformat(),
                            'Index close date': day.isoformat(), 'Index close': float(frame.iloc[-1]['Close']),
                            f'{name} expiry RV': value, f'{name} expiry': row['Expiry'],
                            f'{name} training through': day.isoformat(), f'{name} as of': origin.isoformat(),
                            f'{name} available at': released.isoformat(), f'{name} version': result.get('Version')}
                con.execute('INSERT OR IGNORE INTO close_forecasts VALUES (?,?,?,?,?,?)', (*key, json.dumps(evidence)))
