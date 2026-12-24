"""Refresh completed broker candles and publish the daily EGARCH artifact."""
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
from functools import cache
from io import StringIO
import json
from pathlib import Path
import shutil
import sys
import tempfile
from threading import Lock
from urllib.parse import quote, urlencode
from urllib.request import Request, urlopen

import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from scripts.publish_live_state import build, verify_forecast_availability, write_state  # noqa: E402
from scripts.public_artifact import fetch_json  # noqa: E402
from scripts.snapshot_membership import active_chain_times, public_nfo_window  # noqa: E402
from volatility_lab.core.market_data import IST, candles_to_frame  # noqa: E402
from volatility_lab.core.market_calendar import CalendarHorizonError, completed_session, require_sourced  # noqa: E402
from volatility_lab.ingestion.google_archive_sync import validate_report  # noqa: E402
from volatility_lab.core.vol_lib import validate_ohlc  # noqa: E402
from volatility_lab.storage.references import text_digest  # noqa: E402
from volatility_lab.forecasting.expiry_forecast import sessions  # noqa: E402
from volatility_lab.forecasting.egarch import TRAINING_RETURNS  # noqa: E402

KEYS = {'NIFTY': 'NSE_INDEX|Nifty 50', 'BANKNIFTY': 'NSE_INDEX|Nifty Bank'}


def restore_completed_close(frame, symbol, expected, row, digest, *, full_history=False):
    """Accept one previously published Upstox bar only if it reproduces the training input."""
    if (not isinstance(row, list) or len(row) != 5 or row[0] != str(expected)
            or any(type(price) not in (float, int) for price in row[1:])
            or len(frame) < TRAINING_RETURNS or frame.index[-1].date() >= expected):
        raise ValueError(f'{symbol} missing a completed session on {expected}. No matching saved close.')
    last = pd.DataFrame([row], columns=['Date', 'Open', 'High', 'Low', 'Close'])
    last['Date'] = pd.to_datetime(last.Date)
    restored = validate_ohlc(pd.concat([frame.reset_index(), last], ignore_index=True))
    training = restored.tail(TRAINING_RETURNS + 1)
    if list(training.index.date) != sessions(training.index[0].date(), expected):
        raise ValueError(f'{symbol} has a gap or unexpected session before {expected}.')
    source = restored if full_history else training
    raw = source.to_csv(date_format='%Y-%m-%d', lineterminator='\n').encode()
    if text_digest(raw) != digest:
        raise ValueError(f'{symbol} saved close does not reproduce the verified training data for {expected}.')
    print(f'{symbol} {expected} verified the saved Upstox close against the prior training checksum.')
    return restored


def published_closes(expected, now):
    """Read both existing publications once, only during a gap at the daily handover."""
    from scripts.daily_candle_history import fetch_bundle
    from scripts.retain_published_forecasts import forecast_fields
    rank, forecasts, _, sources = forecast_fields(fetch_json('live_state.json', 4_000_000), now)
    if rank[0] != expected:
        raise ValueError(f'No verified publication for completed session {expected}.')
    bundle = fetch_bundle()
    if bundle['through'] != str(expected):
        raise ValueError('Daily history and forecast dates differ.')
    result = {}
    for symbol in KEYS:
        name = symbol.lower() + '_one_year.csv'
        item = bundle['files'][name]
        row = list(next(pd.read_csv(StringIO(item['csv'])).tail(1).itertuples(index=False, name=None)))
        if item['sha256'] != sources[name] or row[-1] != forecasts[symbol]['closing_risk']['close']:
            raise ValueError(f'{symbol} daily history differs from the published forecast.')
        result[symbol] = row, sources[name]
    return result


def merge_candles(existing, candles, expected, *, symbol='Broker', previous=None):
    existing = validate_ohlc(existing)
    incoming = candles_to_frame(candles, expected)
    merged = pd.concat([existing.reset_index(), incoming]).drop_duplicates('Date', keep='last')
    merged = validate_ohlc(merged)
    merged = merged.loc[merged.index <= pd.Timestamp(expected)]
    # An internal gap would turn a multi-session move into one daily model return.
    first = merged.tail(TRAINING_RETURNS + 1).index[0].date()
    required = sessions(min(first, existing.index[-1].date() + timedelta(days=1)), expected)
    unexpected = set(merged.loc[str(first):].index.date) - set(required)
    if unexpected:
        raise ValueError(f'Unexpected daily bar on closed session {min(unexpected)}')
    missing = [day for day in required if pd.Timestamp(day) not in merged.index]
    if missing == [expected] and previous is not None:
        merged = restore_completed_close(merged, symbol, expected, *previous(symbol), full_history=True)
    elif missing or merged.index[-1].date() != expected:
        raise ValueError(f'{symbol} history is missing a completed session on {missing[0] if missing else expected}.')
    return merged.reset_index()


def fetch(url, params):
    request = Request(url + ('?' + urlencode(params) if params else ''), headers={
        'User-Agent': 'VolatilityLab/1.0 (daily candle publisher; +https://volatilitylab.in)',
        'Accept': 'application/json',
    })
    with urlopen(request, timeout=45) as response:
        payload = json.load(response)
    if not isinstance(payload, dict) or payload.get('error'):
        raise ValueError('Broker relay returned an error.')
    return payload


def refresh_daily_candles(data, expected, now=None, allow_published=False):
    completed = completed_session(now or datetime.now(IST))
    if expected > completed:
        raise ValueError('Cannot publish an unfinished exchange session.')
    lock = Lock()

    @cache
    def prior():
        return published_closes(expected, now or datetime.now(IST))

    def previous(symbol):
        with lock:
            return prior()[symbol]

    with ThreadPoolExecutor(max_workers=len(KEYS)) as pool:
        futures = [pool.submit(_refresh_index_candles, data, symbol, key, expected, completed,
                               previous if allow_published and expected == completed else None)
                   for symbol, key in KEYS.items()]
        for future in futures:
            future.result()


def _refresh_index_candles(data, symbol, key, expected, completed, previous=None):
    name = symbol.lower() + '_one_year.csv'
    existing = pd.read_csv(ROOT / 'volatility_lab/data' / name)
    start = pd.Timestamp(existing.Date.max()).date() - timedelta(days=7)
    instrument = quote(key, safe='')
    endpoint = f'https://api.upstox.com/v3/historical-candle/{instrument}/days/1/{expected}/{start}'
    response = fetch(endpoint, {})
    if response.get('status') != 'success':
        raise ValueError('Daily candle request failed')
    payload = response.get('data') or {}
    candles = list(payload.get('candles') or [])
    if expected == completed and not any(str(row[0]).startswith(str(expected)) for row in candles):
        # The historical feed and the current-session feed roll over independently.
        # Across midnight, accept only the daily candle for the completed exchange session.
        intraday = fetch(f'https://api.upstox.com/v3/historical-candle/intraday/{instrument}/days/1', {})
        if intraday.get('status') == 'success':
            bars = (intraday.get('data') or {}).get('candles') or []
            if len(bars) == 1:
                stamp = pd.Timestamp(bars[0][0])
                if stamp.tzinfo is not None and stamp.tz_convert(IST).date() == expected:
                    candles.append(bars[0])
    frame = merge_candles(existing, candles, expected, symbol=symbol, previous=previous)
    frame.to_csv(data / name, index=False, date_format='%Y-%m-%d')


def write_public_snapshot(snapshot, output, now):
    if snapshot.get('mode') != 'snapshot' or snapshot.get('pending') or snapshot.get('errors'):
        raise ValueError('No complete broker snapshot')
    fields = ('provider', 'schema', 'status', 'mode', 'nfo_session_validated', 'day', 'retrieved_at',
              'records', 'catalogue', 'risk_metrics', 'exchange_calendar', 'daily_history', 'closing_risk')
    saved = {key: snapshot[key] for key in fields if key in snapshot}
    window = snapshot.get('nfo_window')
    if window is not None:
        saved['nfo_window'] = public_nfo_window(window, snapshot['day'])
    validate_report(saved)
    captured = pd.Timestamp(saved['retrieved_at'])
    if captured > now:
        raise ValueError('Snapshot timestamp is in the future')
    for symbol in KEYS:
        active_chain_times(saved, symbol, captured)
    output.write_text(json.dumps(saved, separators=(',', ':'), allow_nan=False), encoding='utf-8')


def retain_snapshot(output):
    previous = fetch_json('latest-snapshot.json', 20_000_000)
    write_public_snapshot(previous, output, datetime.now(IST))
    print('Retained broker snapshot captured at', previous['retrieved_at'])


def attach_surface_references(state, surface):
    """Attach the observed front IV only to its dated forecast. Models still train on spot."""
    for symbol, series in state['forecasts'].items():
        context = surface.get(symbol)
        for point in series['expiries']:
            point.pop('observed_surface', None)
            if (not context or context['through'] != point['training_through']
                    or context['expiry'] != point['expiry'] or point.get('egarch') is None):
                continue
            if datetime.fromisoformat(context['available_at']) <= datetime.fromisoformat(point['as_of']):
                point['observed_surface'] = {
                    key: context[key] for key in ('through', 'available_at', 'expiry', 'expiry_source', 'source',
                                                  'atm_iv_pct', 'calibration_id') if key in context
                }


def refresh(now=None, candle_history=None):
    now = now or datetime.now(IST)
    try:
        require_sourced(now.astimezone(IST).date())
    except CalendarHorizonError as exc:
        raise ValueError('Exchange session unavailable for today. Retain dated forecasts.') from exc
    expected = completed_session(now)
    config = json.loads((ROOT / 'volatility_lab/cloud/apps_script/sync_config.json').read_text())
    url = config['web_app_url']
    html = (ROOT / 'docs/index.html').read_text(encoding='utf-8')
    # Stage both histories and model output before replacing any published files.
    with tempfile.TemporaryDirectory(prefix='vl-forecast-') as temp:
        data = Path(temp)
        # Chart history can consume the same verified daily candles when the
        # independent live catalogue or forecast step is unavailable.
        def stage_candles():
            refresh_daily_candles(data, expected, now, candle_history is not None)
            if candle_history is not None:
                from scripts.daily_candle_history import write_bundle
                write_bundle(data, candle_history)

        with ThreadPoolExecutor(max_workers=1) as pool:
            candles = pool.submit(stage_candles)
            snapshot = fetch(url, {})
            try:
                write_public_snapshot(snapshot, ROOT / 'docs/latest-snapshot.json', now)
            except (KeyError, TypeError, ValueError) as exc:
                print('Current response cannot supply the saved dashboard snapshot:', exc)
            candles.result()
        catalogue = snapshot.get('catalogue', {}).get('indices', {})
        if not str(expected) <= (snapshot.get('catalogue') or {}).get('day', '') <= now.astimezone(IST).date().isoformat():
            raise ValueError('No broker expiry catalogue for the completed session or later.')
        state = build(html, data, as_of=now, catalogue=catalogue)
        published = json.loads((ROOT / 'docs/live_state.json').read_bytes())
        prior = published.get('surface_history')
        if prior:
            state['surface_history'] = prior
            state['surface_published_at'] = published.get('surface_published_at')
            attach_surface_references(state, prior)
        for series in state['forecasts'].values():
            if series['training_through'] != str(expected):
                raise ValueError('Forecast training date does not match the latest completed session.')
            verify_forecast_availability(series['expiries'], require_estimates=True)
        state['forecast_update'] = {'completed_session': str(expected), 'generated_at': datetime.now(IST).isoformat(),
                                    'provider': 'Upstox daily candles', 'status': 'complete'}
        for symbol in KEYS:
            name = symbol.lower() + '_one_year.csv'
            shutil.copyfile(data / name, ROOT / 'volatility_lab/data' / name)
        manifest_path = ROOT / 'volatility_lab/data/reference-manifest.json'
        manifest = json.loads(manifest_path.read_text())
        for symbol in KEYS:
            name = symbol.lower() + '_one_year.csv'
            manifest['files'][name] = text_digest((data / name).read_bytes())
        manifest_path.write_text(json.dumps(manifest, indent=2) + '\n', encoding='utf-8')
        write_state(html, state)
    print('Published EGARCH trained through', expected)


if __name__ == '__main__':
    import argparse
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument('--candle-history', type=Path)
    mode.add_argument('--retain-snapshot', type=Path)
    args = parser.parse_args()
    if args.retain_snapshot:
        retain_snapshot(args.retain_snapshot)
    else:
        refresh(candle_history=args.candle_history)
