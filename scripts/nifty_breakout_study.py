"""Run the fixed 2008–2015 index-direction screen registered in ae668de."""
import argparse
import csv
from datetime import date, datetime, timedelta, timezone
import hashlib
from io import BytesIO, StringIO
import json
from pathlib import Path
import sys
from zipfile import ZipFile

import numpy as np
import pandas as pd
import requests

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from volatility_lab.core.market_calendar import IST
from volatility_lab.core.vol_lib import validate_ohlc

UPSTOX = 'https://api.upstox.com/v3/historical-candle/NSE_INDEX%7CNifty%2050/days/1/2015-12-31/2007-12-01'
CALENDAR = ('https://query1.finance.yahoo.com/v8/finance/chart/%5ENSEI'
            '?period1=1196467200&period2=1451606400&interval=1d')
ARCHIVE = 'https://nsearchives.nseindia.com/content/'
START, END = date(2008, 1, 1), date(2015, 12, 31)


def receipt(folder, name, url):
    path = folder / name
    if not path.exists():
        r = requests.get(url, timeout=(10, 35), headers={'User-Agent': 'VolatilityLabResearch/1.0'})
        r.raise_for_status()
        path.write_bytes(r.content)
    return path.read_bytes()


def session_proof(day, folder):
    """A dated index record or a positive-volume NSE bhavcopy row establishes a session."""
    mon = day.strftime('%b').upper()
    cm = f'historical/EQUITIES/{day:%Y}/{mon}/cm{day:%d}{mon}{day:%Y}bhav.csv.zip'
    idx = f'indices/ind_close_all_{day:%d%m%Y}.csv'
    fo = f'historical/DERIVATIVES/{day:%Y}/{mon}/fo{day:%d}{mon}{day:%Y}bhav.csv.zip'
    # Prefer an already archived receipt so offline reproduction uses the same evidence.
    paths = [idx, cm, fo]
    for path in sorted(paths, key=lambda s: not (folder / Path(s).name).exists()):
        try:
            raw = receipt(folder, Path(path).name, ARCHIVE + path)
        except requests.HTTPError as exc:
            if exc.response.status_code in (403, 404):
                continue
            raise
        if path == idx:
            rows = csv.DictReader(StringIO(raw.decode('utf-8-sig')))
            valid = any(r['Index Date'] == day.strftime('%d-%m-%Y') and r['Index Name'].strip().lower()
                        in ('nifty 50', 'cnx nifty', 's&p cnx nifty') for r in rows)
        else:
            with ZipFile(BytesIO(raw)) as archive:
                member = Path(path).name.removesuffix('.zip')
                rows = csv.DictReader(StringIO(archive.read(member).decode('utf-8-sig')))
                valid = any(datetime.strptime(r['TIMESTAMP'].strip(), '%d-%b-%Y').date() == day
                            and float(r.get('TOTTRDQTY', r.get('CONTRACTS', '0'))) > 0 for r in rows)
        if valid:
            return {'path': path, 'sha256': hashlib.sha256(raw).hexdigest()}
    raise ValueError(f'No independent NSE session evidence for {day}')


def daily_prices(candles):
    rows = []
    for stamp, op, hi, lo, close, *_ in candles:
        ts = datetime.fromisoformat(stamp)
        if ts.utcoffset() != timedelta(hours=5, minutes=30) or ts.time() != datetime.min.time():
            raise ValueError('Expected an IST daily session stamp')
        if not date(2007, 12, 1) <= ts.date() <= END:
            raise ValueError('Candle outside registered retrieval interval')
        rows.append((ts.date(), op, hi, lo, close))
    frame = pd.DataFrame(rows, columns=['Date', 'Open', 'High', 'Low', 'Close'])
    return validate_ohlc(frame.drop_duplicates())


def directions_and_returns(frame):
    prev = frame.Close.shift(1)
    side = (prev > frame.High.shift(2)).astype(int) - (prev < frame.Low.shift(2)).astype(int)
    return pd.DataFrame({'side': side, 'bps': 10000 * (frame.Close / frame.Open - 1)}, index=frame.index)


def screen(data):
    side = data.side.to_numpy()
    ret = data.bps.to_numpy()
    n = len(data)
    daily = side * ret
    mean = float(daily.mean())
    adjusted = float(mean - side.mean() * ret.mean())
    rng = np.random.default_rng(20261202)
    draws = []
    for first in range(0, 10000, 100):
        starts = rng.integers(n, size=(min(100, 10000-first), (n+4)//5))
        indices = ((starts[:, :, None] + np.arange(5)) % n).reshape(len(starts), -1)[:, :n]
        gross = daily[indices].mean(axis=1)
        net_drift = gross - side[indices].mean(axis=1) * ret[indices].mean(axis=1)
        draws.append(np.column_stack([gross, net_drift]))
    lo, adj_lo = np.percentile(np.concatenate(draws), 5, axis=0)
    count = int(np.count_nonzero(side))
    return {'sessions': n, 'signals': count, 'longs': int(sum(side > 0)), 'shorts': int(sum(side < 0)),
            'mean_bps_per_session': mean, 'lower_95_bps': float(lo), 'drift_adjusted_bps': adjusted,
            'adjusted_lower_95_bps': float(adj_lo),
            'screen': 'PASS' if count >= 250 and lo > 0 and adj_lo > 0 else 'FAIL'}


def run(folder):
    folder.mkdir(parents=True, exist_ok=True)
    raw = receipt(folder, 'upstox.json', UPSTOX)
    payload = json.loads(raw)
    if payload.get('status') != 'success':
        raise ValueError('Upstox history unavailable')
    frame = daily_prices(payload['data']['candles'])
    chart = json.loads(receipt(folder, 'calendar.json', CALENDAR))['chart']['result'][0]
    if chart['meta']['symbol'] != '^NSEI' or chart['meta']['currency'] != 'INR':
        raise ValueError('Wrong independent index calendar')
    dates = {datetime.fromtimestamp(t, timezone.utc).astimezone(IST).date()
             for t, c in zip(chart['timestamp'], chart['indicators']['quote'][0]['close'], strict=True) if c is not None}
    actual = set(frame.index.date)
    if dates - actual or min(actual) >= START or max(actual) != END or len(frame.loc[:'2007-12-31']) < 2:
        raise ValueError(f'Incomplete fixed evaluation or initialization dates: {sorted(dates-actual)}')
    proofs = {str(d): session_proof(d, folder) for d in sorted(actual-dates)}
    data = directions_and_returns(frame).loc[START.isoformat():END.isoformat()]
    result = screen(data)
    result.update(first=data.index[0].date().isoformat(), last=data.index[-1].date().isoformat(),
                  upstox_sha256=hashlib.sha256(raw).hexdigest(),
                  independent_calendar_sha256=hashlib.sha256('\n'.join(str(d) for d in sorted(dates)).encode()).hexdigest(),
                  additional_nse_session_receipts=proofs)
    for group, groups in [('year', data.groupby(data.index.year)), ('side', data.groupby('side'))]:
        result[group] = {str(k): {'sessions': len(g), 'signed_mean_bps': float((g.side*g.bps).mean())}
                         for k, g in groups}
    return result


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--receipts', type=Path, required=True, help='Directory to cache original source receipts')
    args = parser.parse_args()
    print(json.dumps(run(args.receipts), indent=2, allow_nan=False))
