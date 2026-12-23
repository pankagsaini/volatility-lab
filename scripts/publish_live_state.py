"""Publish dated, read-only desk references from the canonical local archive."""
from datetime import datetime, timedelta, date
from zoneinfo import ZoneInfo
import hashlib
import json
import math
import re
import sys
from pathlib import Path

import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from volatility_lab.ingestion.snapshot_risk import prior_close_metrics  # noqa: E402
from volatility_lab.core.vol_lib import rv_snapshot  # noqa: E402
from volatility_lab.core.market_calendar import LAST_SOURCED_HOLIDAY_YEAR, completed_session, is_trading_day, session_window  # noqa: E402
from volatility_lab.forecasting.expiry_forecast import ESTIMATED_CALENDAR, HORIZON_CAP, TermStructureForecast, estimated_session_count  # noqa: E402


def build(html, data, as_of=None, catalogue=None):
    catalog = json.loads(re.search(r'var marketCatalog = (.*);', html)[1])
    if catalogue is not None:
        for symbol in catalog:
            dates = catalogue.get(symbol, {}).get('option_expiries')
            if (not isinstance(dates, list) or not dates or len(set(dates)) != len(dates)
                    or any(date.fromisoformat(day).isoformat() != day for day in dates)):
                raise ValueError(f'Missing or invalid broker expiry catalogue for {symbol}.')
            catalog[symbol] = [{'expiry': day} for day in dates]
    return build_catalog(catalog, data, as_of)


def _verified_horizon(point, expiry):
    """Count sessions after the training close using the current calendar revision."""
    try:
        through = date.fromisoformat(point["training_through"])
        window = session_window(through)
        if not window or through >= expiry or (expiry - through).days > 3660:
            return False
        if point.get("as_of") is not None and datetime.fromisoformat(point["as_of"]) != window[1]:
            return False
    except (TypeError, KeyError, ValueError):
        return False
    count = sum(is_trading_day(through + timedelta(days=i), include_special=True)
                for i in range(1, (expiry - through).days + 1))
    return type(point.get("sessions")) is int and count == point["sessions"] and 0 < count <= HORIZON_CAP


def withhold_provisional_forecasts(points):
    """Reapply today's sourced calendar gates to forecasts retained from older releases."""
    for point in points:
        expiry = date.fromisoformat(point['expiry'])
        if expiry.year <= LAST_SOURCED_HOLIDAY_YEAR:
            if point.get('calendar_status') == ESTIMATED_CALENDAR:
                point.update(status='Official calendar available; forecast refresh required')
                for field in ('egarch', 'sessions', 'observed_surface'):
                    point.pop(field, None)
            point.pop('estimated_egarch', None)
            point.pop('estimated_sessions', None)
        if expiry.year > LAST_SOURCED_HOLIDAY_YEAR:
            if point.get('calendar_status') == ESTIMATED_CALENDAR:
                for field in ('egarch', 'sessions', 'observed_surface'):
                    point.pop(field, None)
                continue
            point.update(calendar_status='Provisional future holidays', status='Awaiting sourced exchange calendar')
        elif session_window(expiry) is None:
            point.update(calendar_status='Closed or unverified session', status='Expiry is not a verified trading session.')
        elif point.get('egarch') is not None:
            if _verified_horizon(point, expiry):
                continue
            point.update(status='Calendar revised; forecast refresh required')
        else:
            continue
        for field in ('egarch', 'sessions', 'observed_surface'):
            point.pop(field, None)


def verify_forecast_availability(points, *, require_estimates=False, released_at=None):
    """Validate fitted values against their distinct official or estimated horizons."""
    if not points:
        raise ValueError('No eligible EGARCH forecasts produced.')
    from volatility_lab.core.market_calendar import sourced_year_at
    horizon = LAST_SOURCED_HOLIDAY_YEAR
    if released_at is not None:
        if released_at.tzinfo is None:
            raise ValueError('Forecast release requires an explicit timezone')
        horizon = sourced_year_at(released_at.astimezone(ZoneInfo('Asia/Kolkata')).date())
    seen = set()
    for row in points:
        expiry = date.fromisoformat(row['expiry'])
        if expiry in seen:
            raise ValueError(f'Duplicate EGARCH forecast for {expiry}.')
        seen.add(expiry)
        value = row.get('egarch')
        if require_estimates or 'as_of' in row:
            close = session_window(date.fromisoformat(row.get('training_through') or ''))
            if not close or datetime.fromisoformat(row.get('as_of') or '') != close[1]:
                raise ValueError(f'Invalid EGARCH training close for {expiry}.')
        if expiry.year <= horizon:
            if (row.get('calendar_status') == ESTIMATED_CALENDAR
                    or any(key in row for key in ('estimated_sessions', 'estimated_egarch'))):
                raise ValueError(f'Superseded estimate for {expiry}.')
            if value is not None and (require_estimates or 'sessions' in row) and not _verified_horizon(row, expiry):
                raise ValueError(f'Invalid EGARCH horizon for {expiry}.')
        if expiry.year > horizon:
            if value is not None:
                raise ValueError(f'Unverified EGARCH session for {expiry}.')
            if row.get('calendar_status') != ESTIMATED_CALENDAR and not require_estimates:
                continue  # A retained pre-estimate release can still show its verified references.
            count = estimated_session_count(row['training_through'], expiry, sourced_year=horizon)
            if not 0 < count <= HORIZON_CAP and row.get('estimated_egarch') is None:
                continue
            if (row.get('calendar_status') != ESTIMATED_CALENDAR or type(row.get('estimated_sessions')) is not int
                    or row['estimated_sessions'] != count or not 0 < count <= HORIZON_CAP):
                raise ValueError(f'Invalid estimated EGARCH horizon for {expiry}.')
            value = row.get('estimated_egarch')
        elif session_window(expiry) is None:
            if value is not None:
                raise ValueError(f'Unverified EGARCH session for {expiry}.')
            continue
        if (type(value) not in (int, float) or not math.isfinite(value) or value <= 0
                # arch can use its slower Python implementation for the same valid fit.
                or row.get('status', 'Ready') not in ('Ready', 'PerformanceWarning')):
            raise ValueError(f'No eligible EGARCH forecast for {expiry}.')


def build_catalog(catalog, data, as_of):
    state = {'schema': 1, 'forecasts': {}, 'sources': {}}
    cutoff = str(completed_session(as_of or datetime.now(ZoneInfo('Asia/Kolkata'))))
    for symbol, rows in catalog.items():
        path = data / f'{symbol.lower()}_one_year.csv'
        frame = pd.read_csv(path).sort_values('Date')
        # Forecasts have their own as-of date. Browser comparisons independently
        # require IV and forecast timestamps to align.
        frame = frame.loc[frame.Date <= cutoff].copy()
        through = str(frame['Date'].iloc[-1])
        closing_window = session_window(through)
        if closing_window is None:
            raise ValueError('No verified exchange close for latest price history.')
        anchor = pd.Timestamp(closing_window[1])
        risk = rv_snapshot(frame)
        series = {'training_through': through, 'yang_zhang20': 100 * risk['yang_zhang_rv'], 'expiries': []}
        series['closing_risk'] = prior_close_metrics(frame, date.fromisoformat(through) + timedelta(days=1))
        forecast = TermStructureForecast(frame, anchor)
        for row in sorted(rows, key=lambda entry: entry['expiry']):
            if row['expiry'] <= through:
                continue
            point = {'expiry': row['expiry'], 'as_of': anchor.isoformat(), 'training_through': through}
            try:
                model = forecast.for_expiry(row['expiry'], estimate_calendar=True)
            except ValueError as exc:
                point['status'] = str(exc)
            else:
                point['as_of'] = model['Forecast as of']
                point['status'] = model['EGARCH status']
                point.update(model=model['Model'], sessions=model['Trading sessions'], training_returns=model['Training returns'], calendar_status=model['Calendar status'], simulations=model['Simulations'], seed=model['Simulation seed'])
                value = model['EGARCH expiry RV']
                estimate = point['calendar_status'] == ESTIMATED_CALENDAR
                if estimate:
                    point['estimated_sessions'] = point.pop('sessions')
                point['estimated_egarch' if estimate else 'egarch'] = round(value, 7) if math.isfinite(value) else None
            series['expiries'].append(point)
        withhold_provisional_forecasts(series['expiries'])
        state['forecasts'][symbol] = series
        state['sources'][path.name] = hashlib.sha256(path.read_text(encoding='utf-8').encode()).hexdigest()
    return state


def publish():
    page = ROOT / 'docs/index.html'
    html = page.read_text(encoding='utf-8')
    state = build(html, ROOT / 'volatility_lab' / 'data')
    write_state(html, state)


def write_state(html, state, *, root=None):
    root = root or ROOT
    page = root / 'docs/index.html'
    compact = json.dumps(state, ensure_ascii=True, separators=(',', ':'), allow_nan=False).replace('<', '\\u003c')
    pattern = r'(<script type="application/json" id="deskPublicState">).*?(</script>)'
    html, count = re.subn(pattern, lambda m: m[1] + compact + m[2], html, flags=re.S)
    if count != 1:
        raise ValueError('Expected exactly one embedded desk state.')
    (root / 'docs' / 'live_state.json').write_text(compact + '\n', encoding='utf-8', newline='\n')
    page.write_text(html, encoding='utf-8', newline='\r\n')


if __name__ == '__main__':
    publish()
