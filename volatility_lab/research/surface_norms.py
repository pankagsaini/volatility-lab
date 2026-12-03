"""Prior-session statistics for comparable 15:15 IST rolling surfaces."""
from collections import Counter
from datetime import date, timedelta
from statistics import mean, stdev

import pandas as pd

from volatility_lab.core.market_calendar import IST, last_trading_day_on_or_before
from volatility_lab.pricing.pricing_policy import number, timestamp

METRICS = (
    'atm_iv_pct', 'dte_atm_iv_pct', 'term_slope_pp', 'vrp_pp',
    'iv_minus_garch_pp', 'iv_minus_egarch_pp',
    *(f'{shape}_{k}_pp' for k in (2, 3, 5) for shape in ('skew', 'butterfly')),
)
MIN_SESSIONS = 20


def _available(row, cutoff):
    received = timestamp(row.get('available_at'))
    mark = timestamp(row.get('minute'))
    if not received or not mark or not mark <= received <= cutoff:
        return False
    local = mark.astimezone(IST)
    if (local.hour, local.minute, local.second) != (15, 15, 0) or local.date().isoformat() != row.get('date'):
        return False
    cycles = {'NIFTY': ('WEEK', 'MONTH'), 'BANKNIFTY': ('MONTH',), 'SENSEX': ('WEEK', 'MONTH'),
              'FINNIFTY': ('MONTH',), 'MIDCPNIFTY': ('MONTH',)}
    if row.get('cycle') not in cycles.get(row.get('symbol'), ()):
        return False
    return row.get('source') == 'upstox_live' or (
        row.get('source') == 'dhan_historical' and bool(row.get('calibration_id'))
    )


def _dte(row):
    if row.get('source') == 'dhan_historical' and row.get('expiry_source') not in (
        'calendar_and_traded_candles', 'dated_catalogue_and_changing_open_interest'
    ):
        return None
    try:
        days = (date.fromisoformat(row['expiry']) - date.fromisoformat(row['date'])).days
        return days if days >= 0 else None
    except (KeyError, TypeError, ValueError):
        return None


def _daily_rows(rows):
    """Prefer the observed Upstox surface, including its missing wings."""
    chosen = {}
    for row in rows:
        day = row['date']
        priority = (row['source'] == 'upstox_live', timestamp(row['available_at']))
        if day not in chosen or priority > chosen[day][0]:
            chosen[day] = (priority, row)
    return [chosen[day][1] for day in sorted(chosen)]


def _norm(metric, rows, current, start):
    field = 'atm_iv_pct' if metric == 'dte_atm_iv_pct' else metric
    current_dte = _dte(current)
    target = number(current.get(field))
    if metric == 'dte_atm_iv_pct' and current_dte is None:
        target = None

    observations = []
    for row in rows:
        value = number(row.get(field))
        if value is None:
            continue
        if metric == 'dte_atm_iv_pct':
            dte = _dte(row)
            if current_dte is None or dte is None or abs(current_dte - dte) > 3:
                continue
        observations.append((row, value))

    values = [v for _, v in observations]
    n = len(values)
    receipts = [timestamp(r.get('available_at')) for r, _ in observations]
    receipts.append(timestamp(current.get('available_at')))
    known = max((stamp for stamp in receipts if stamp is not None), default=None)
    counts = Counter(r['source'] for r, _ in observations)
    sources = set(counts)
    if target is not None and current.get('source'):
        sources.add(current['source'])
    result = {
        'value': target, 'rank': None, 'percentile': None, 'z_score': None, 'n': n,
        'available_at': known.isoformat() if known else None,
        'start': observations[0][0]['date'] if n else None, 'end': observations[-1][0]['date'] if n else None,
        'window_start': start, 'min_sessions': MIN_SESSIONS, 'sources': dict(counts),
        'source': 'blended' if len(sources) > 1 else next(iter(sources), None),
        'calibration_ids': sorted({r['calibration_id'] for r, _ in observations if r.get('calibration_id')}),
        'status': 'unavailable' if target is None else 'insufficient_history' if n < MIN_SESSIONS else 'available',
    }
    if metric == 'term_slope_pp':
        result['backwardation_pct'] = 100 * sum(x < 0 for x in values) / n if n >= MIN_SESSIONS else None
    if result['status'] == 'available':
        low, high = min(values), max(values)
        if high > low:
            result['rank'] = min(100.0, max(0.0, 100.0 * (target - low) / (high - low)))
            result['z_score'] = (target - mean(values)) / stdev(values)
        result['percentile'] = 100.0 * (sum(x < target for x in values) + 0.5 * values.count(target)) / n
    return result


def _horizons(day):
    for years in (1, 3, 5):
        yield f'{years}y', (pd.Timestamp(day) - pd.DateOffset(years=years)).date().isoformat()


def close_forecast_norms(records, current, as_of):
    """Exact-close contract IV minus expiry FRV, matched to prior DTE ±3 days.

    Each model must carry its own dated training/valuation and availability.
    Retain one nearest-DTE contract per day on the same broker/config basis.
    """
    from volatility_lab.core.market_calendar import session_window
    from volatility_lab.storage.snapshot_history import broker_sourced

    cutoff = timestamp(as_of)
    if not cutoff or not broker_sourced(current):
        return {}

    def comparable(record):
        if record.get('IV variance clock') != '245-session':
            return None
        if not broker_sourced(record) or any(record.get(key) != current.get(key) for key in ('Instrument', 'Config', 'Source')):
            return None
        quote = timestamp(record.get('As of'))
        receipt = timestamp(record.get('Retrieved at') or record.get('AvailableAt'))
        supplied = record.get('AvailableAt') or record.get('Available at')
        available = timestamp(supplied) if supplied else receipt
        iv = number(record.get('IV'))
        spot_receipt = timestamp(record['Index quote received at']) if 'Index quote received at' in record else receipt
        if (not quote or not receipt or not available or not spot_receipt or not quote <= spot_receipt <= available
                or not receipt <= available
                or available > cutoff or iv is None or iv <= 0):
            return None
        day = quote.astimezone(IST).date()
        try:
            window = session_window(day)
            expiry = date.fromisoformat(record['Expiry'])
        except (ValueError, TypeError, KeyError):
            return None
        if (not window or expiry <= day or not window[1] <= quote < window[1] + timedelta(minutes=1)
                or not window[1] <= max(receipt, spot_receipt) < window[1] + timedelta(minutes=1)
                or receipt < window[1]):
            return None
        row = {'date': day.isoformat(), 'expiry': expiry.isoformat(), 'source': 'upstox_live',
               'available_at': max(receipt, available).isoformat()}
        for model in ('GARCH', 'EGARCH'):
            prediction = number(record.get(f'{model} expiry RV'))
            origin = timestamp(record.get(f'{model} as of'))
            released = timestamp(record.get(f'{model} available at'))
            if (prediction is not None and prediction > 0 and origin == window[1] and released
                    and origin <= released <= cutoff and record.get(f'{model} training through') == row['date']
                    and record.get(f'{model} expiry') == row['expiry']):
                field = f'iv_minus_{model.lower()}_pp'
                row[field] = iv - prediction
                row[field + '_available_at'] = max(receipt, available, released).isoformat()
        return row

    target = comparable(current)
    if not target or not any(key.startswith('iv_minus_') for key in target):
        return {}
    days = {}
    for record in records:
        row = comparable(record)
        if not row or row['date'] >= target['date']:
            continue
        distance = abs(_dte(row) - _dte(target))
        if distance > 3:
            continue
        for field in ('iv_minus_garch_pp', 'iv_minus_egarch_pp'):
            if row.get(field) is None:
                continue
            key = (row['date'], field)
            priority = (distance, row['expiry'])
            if key not in days or priority < days[key][0]:
                days[key] = (priority, row)
            elif priority == days[key][0] and days[key][1].get(field) != row[field]:
                # Conflicting copies of the same close/expiry are unresolved.
                days[key] = (priority, {**row, field: None})
    return {
        horizon: {
            field: _norm(field, [dict(r, available_at=r.get(field + '_available_at')) for (d, f), (_, r)
                                 in sorted(days.items()) if f == field and d >= start],
                         dict(target, available_at=target.get(field + '_available_at')), start)
            for field in ('iv_minus_garch_pp', 'iv_minus_egarch_pp')
        } for horizon, start in _horizons(target['date'])
    }


def history_norms(history_rows, current_row, *, as_of=None):
    """Each horizon is an inclusive calendar lookback over observed prior sessions.

    Expose sample start/end and counts even for short histories. A reviewed
    Dhan conversion can enter a calculation only after its availability time.
    """
    cutoff = timestamp(current_row.get('available_at') if as_of is None else as_of)
    if cutoff is None or not _available(current_row, cutoff):
        return {}
    day = current_row['date']
    candidates = [r for r in history_rows if r.get('symbol') == current_row['symbol'] and r.get('cycle') == current_row['cycle']
                  and isinstance(r.get('date'), str) and r['date'] < day and _available(r, cutoff)]
    norms = {}
    for horizon, start in _horizons(day):
        rows = [r for r in candidates if r['date'] >= start]
        ids = {r['calibration_id'] for r in rows if r['source'] == 'dhan_historical'}
        calibration = current_row.get('calibration_id')
        if calibration or len(ids) > 1:
            rows = [r for r in rows if r['source'] == 'upstox_live' or r['calibration_id'] == calibration]
        rows = _daily_rows(rows)
        norms[horizon] = {}
        for metric in METRICS:
            if metric in ('iv_minus_garch_pp', 'iv_minus_egarch_pp'):
                # The expiry models require a completed-session origin. A
                # 15:15 IV cannot qualify even when a later fit exists on disk.
                norms[horizon][metric] = _norm(metric, [], {}, start)
            else:
                norms[horizon][metric] = _norm(metric, rows, current_row, start)
    return norms


def prior_surface_context(history_rows, as_of):
    """A decision gets the preceding exchange session's surface only if received."""
    cutoff = timestamp(as_of)
    if cutoff is None:
        return {}
    try:
        prior = last_trading_day_on_or_before(cutoff.astimezone(IST).date() - timedelta(days=1), include_special=True)
    except ValueError:
        return {}
    available = [r for r in history_rows if r.get('date') == prior.isoformat() and _available(r, cutoff)]
    if len({(r['symbol'], r['cycle']) for r in available}) != 1:
        return {}
    if not any(r['source'] == 'upstox_live' for r in available) and len({r['calibration_id'] for r in available}) > 1:
        return {}
    matches = _daily_rows(available)
    if not matches:
        return {}
    row = matches[0]
    fields = ('symbol', 'date', 'cycle', 'expiry', 'source', 'calibration_id', 'available_at')
    return {**{key: row.get(key) for key in fields}, 'norms': history_norms(history_rows, row, as_of=cutoff)}
