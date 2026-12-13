"""Publish compact, recorded-only option chains for chronological browser replay."""
from pathlib import Path
import argparse
import datetime as dt
import gzip
import hashlib
import json
import math
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from scripts.rebuild_backtest_archive import (  # noqa: E402
    DEFAULT_ARCHIVE, GEOMETRY, IST, SUPPORTED_INDICES, archive_lot_size, load_closes, prior_session,
    PRIMARY, SECONDARY, SPOT_TOKENS, published_closes, realised_vol, session_files, skew,
)
from volatility_lab.core.option_book import book_issue  # noqa: E402
from volatility_lab.core.market_calendar import expiry_close, session_window  # noqa: E402
from volatility_lab.backtest.broker_charges import rates, CHARGE_MODEL_VERSION  # noqa: E402


def number(value):
    return value if isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value) else None


def event_millis(value):
    """Upstox provides offset-aware ISO strings and Unix milliseconds."""
    if isinstance(value, str) and not value.isdecimal():
        try:
            t = dt.datetime.fromisoformat(value.replace('Z', '+00:00'))
            return int(t.timestamp()*1000) if t.utcoffset() is not None else None
        except (ValueError, OverflowError, OSError):
            return None
    if isinstance(value, str) and value.isdecimal():
        value = int(value)
    return int(value) if number(value) and 946684800000 <= value < 4102444800000 else None


def source_limit(leg, full_quotes, receipt, observed_ms):
    """An enriched chain and its matching full quote must both predate the packet."""
    if receipt is None or receipt > observed_ms:
        return -1
    key = leg.get('instrument_key')
    if key not in full_quotes:
        return receipt
    quote = full_quotes[key]
    received = quote and quote.get('_received_ms', receipt)
    if not received or received > observed_ms:
        return -1
    limit = min(receipt, received)
    if '_received_ms' in quote:
        feed = event_millis(quote.get('timestamp'))
        if feed is None or feed > limit:
            return -1
    return limit


def option_evidence(leg, full_quotes, observed_ms, *, start_ms=0):
    """Pair the actual archive LTP with its trade event. Track book events independently."""
    if not leg.get('instrument_key'):
        return None
    md = leg.get('market_data') or {}
    key = leg['instrument_key']
    q = full_quotes.get(key)
    price = number(md.get('ltp'))
    trade = None
    quoted = event_millis(md.get('quote_timestamp'))
    if price and price > 0:
        if key in full_quotes:
            if q and q.get('instrument_token', key) == key and number(q.get('last_price')) == price:
                trade = event_millis(q.get('last_trade_time'))
                feed = event_millis(q.get('timestamp')) if 'timestamp' in q else quoted
                if trade is not None and (feed is None or not start_ms <= trade <= feed <= observed_ms):
                    trade = None
        elif md.get('quote_source') == 'Upstox /v2/market-quote/quotes':
            trade = event_millis(md.get('last_trade_time'))
    if trade is not None and (not start_ms <= trade <= observed_ms
                              or (quoted is not None and trade > quoted)
                              or (key not in full_quotes and (quoted is None or quoted > observed_ms))):
        trade = None
    book = [number(md.get(k)) for k in ('bid_price', 'ask_price', 'bid_qty', 'ask_qty')]
    if (md.get('quote_source') != 'Upstox /v2/market-quote/quotes' or quoted is None
            or not start_ms <= quoted <= observed_ms or book_issue(*book)):
        return [trade] if trade else None
    return [trade, quoted, *book]


def replay_leg(leg, full_quotes, observed_ms, *, secondary, start_ms=0, receipt_ms=None):
    """Recover full-quote trades from older pilot archives without dating a different chain LTP."""
    md = leg.get('market_data') or {}
    price = number(md.get('ltp'))
    original = price
    limit = source_limit(leg, full_quotes, observed_ms if receipt_ms is None else receipt_ms, observed_ms)
    if secondary:
        chain = leg.get('chain_market_data')
        if isinstance(chain, dict):
            original = number(chain.get('ltp'))
        key = leg.get('instrument_key')
        quote = full_quotes.get(key)
        if key and quote and quote.get('instrument_token') == key:
            last = number(quote.get('last_price'))
            trade = event_millis(quote.get('last_trade_time'))
            feed = event_millis(quote.get('timestamp'))
            if (last and last > 0 and trade is not None and feed is not None
                    and max(start_ms, observed_ms - 120000) <= trade <= feed <= limit):
                price = last
                leg = dict(leg, market_data=dict(md, ltp=price, last_trade_time=quote['last_trade_time']))
    evidence = option_evidence(leg, full_quotes, limit, start_ms=start_ms)
    return price, evidence, original if evidence and evidence[0] else price


def unique_quotes(records):
    """Ambiguous tokens cannot identify a trade event, even when one price happens to match."""
    quotes = {}
    for rec in records:
        if rec.get('label') != 'quotes' or not isinstance(rec.get('data'), dict):
            continue
        for q in rec['data'].values():
            token = q.get('instrument_token') if isinstance(q, dict) else None
            if isinstance(token, str) and token:
                quotes[token] = None if token in quotes else dict(q, _received_ms=event_millis(rec.get('retrieved_at')))
    return quotes


def build(archive, output, *, symbols=PRIMARY, closes=None, market_windows=None):
    output.mkdir(parents=True, exist_ok=True)
    if closes is None:
        closes = {sym: load_closes(sym) for sym in symbols}
    manifest = {'schema': 1, 'geometry': GEOMETRY, 'sessions': [], 'excluded': [],
                'chargeModel': CHARGE_MODEL_VERSION, 'source': 'Captured Upstox LTP; research marks, not execution fills'}
    for day, paths in sorted(session_files(str(archive), set()).items()):
        snapshots = {}
        session_catalogues = {}
        defaults = {}
        bad = 0
        for path in paths:
            try:
                doc = json.loads(gzip.decompress(Path(path).read_bytes()))
                stamp = dt.datetime.fromisoformat(doc['retrieved_at'].replace('Z', '+00:00')).astimezone(IST)
                if doc.get('provider') != 'Upstox' or doc.get('status') not in ('complete', 'partial') or stamp.date().isoformat() != day:
                    continue
                option_only = doc.get('option_only', {}) if doc.get('feed') == 'index-pilot' else {}
                records = doc.get('records', []) + option_only.get('records', [])
                full_quotes = unique_quotes(records)
                observed_ms = int(stamp.timestamp()*1000)
                catalogue = dict(doc.get('catalogue') or {})
                catalogue['indices'] = {**option_only.get('indices', {}), **catalogue.get('indices', {})}
                for rec in records:
                    label = rec.get('label', '')
                    sym, _, exp = label.partition('|')
                    if sym not in symbols or not isinstance(rec.get('data'), list):
                        continue
                    if sym in SECONDARY and (sym not in catalogue['indices']
                                             or doc.get('feed') != 'index-pilot'
                                             or any(row.get('underlying_key') != SPOT_TOKENS[sym]
                                                    or row.get('expiry') != exp for row in rec['data'])):
                        continue
                    expiry_day = dt.date.fromisoformat(exp)
                    if expiry_day < stamp.date():
                        continue
                    if expiry_day == stamp.date():
                        try:
                            cutoff = expiry_close(expiry_day)
                        except ValueError:
                            # A same-day replay requires a verified contract cutoff.
                            continue
                        if stamp >= cutoff:
                            continue
                    if market_windows is None:
                        active = session_window(stamp)
                        if active and stamp >= active[1] + dt.timedelta(minutes=1):
                            active = None
                    else:
                        active = next((period for period in market_windows.get(sym, ())
                                       if period[0] <= stamp < period[1] + dt.timedelta(minutes=1)), None)
                    start_ms = int(active[0].timestamp()*1000) if active else observed_ms + 1
                    receipt_ms = event_millis(rec.get('retrieved_at')) or -1
                    chain_ms = event_millis(rec.get('chain_retrieved_at', rec.get('retrieved_at')))
                    if not chain_ms or not start_ms <= chain_ms <= receipt_ms <= observed_ms:
                        receipt_ms = -1  # Preserve undated marks only.
                    key = (sym, exp)
                    session_catalogues.setdefault(key, catalogue)
                    rows = rec['data']
                    spot = number(rows[0].get('underlying_spot_price')) if rows else None
                    price_only = sym in option_only.get('indices', {})
                    if price_only:
                        spot = None
                    elif not spot or spot <= 0:
                        continue
                    chain = []
                    evidence = {}
                    chain_ltp = {}
                    full = {}
                    for row in rows:
                        k = number(row.get('strike_price'))
                        if not k or k <= 0:
                            continue
                        cell = [k]
                        events = []
                        original = []
                        for side in ('call_options', 'put_options'):
                            leg = row.get(side) or {}
                            price, event, original_price = replay_leg(
                                leg, full_quotes, observed_ms, secondary=sym in SECONDARY and not price_only,
                                start_ms=start_ms, receipt_ms=receipt_ms)
                            events.append(event)
                            original.append(original_price)
                            md, greek = leg.get('market_data') or {}, leg.get('option_greeks') or {}
                            spread = None
                            if event and len(event) == 6 and 0 <= observed_ms - event[1] <= 120000:
                                bid, ask = event[2:4]
                                spread = 200 * (ask-bid)/(ask+bid)
                            cell += [price, number(greek.get('iv')), number(greek.get('delta')),
                                     number(md.get('oi')), spread]
                        chain.append(cell)
                        if any(events):
                            evidence[f'{k:g}'] = events
                        if original != [cell[1], cell[6]]:
                            chain_ltp[f'{k:g}'] = original
                        full[k] = (cell[1], cell[2], cell[3], cell[6], cell[7], cell[8])
                    if not chain:
                        continue
                    atm = min(full, key=lambda k: (abs(k-spot), k)) if spot else None
                    rr, bf = skew(full, atm) if atm is not None else (None, None)
                    if sym not in defaults:
                        candidates = sorted(r['label'].split('|')[1] for r in records
                                            if r.get('label', '').startswith(sym+'|')
                                            and (dt.date.fromisoformat(r['label'].split('|')[1])-stamp.date()).days >= 2)
                        if candidates:
                            defaults[sym] = candidates[0]
                    snapshots.setdefault(key, []).append({'at': stamp.isoformat(), 'spot': spot, 'atm': atm,
                                           'rr25': rr, 'bf25': bf, 'chain': chain,
                                           'source': Path(path).name, **({'quoteEvidence': evidence} if evidence else {}),
                                           **({'chainLtp': chain_ltp} if chain_ltp else {})})
            except (OSError, ValueError, KeyError, TypeError):
                bad += 1
        sessions = {}
        for (sym, exp), points in sorted(snapshots.items()):
            if not points:
                continue
            # Custom positions can use any strike that the collector observed.
            unique = {p['at']: p for p in points}
            points = [unique[k] for k in sorted(unique)]
            prior = prior_session(closes[sym], day)
            prev = next((c for d, c in closes[sym] if d == prior), None)
            lot = archive_lot_size(sym, exp, day, session_catalogues[sym, exp])
            if lot is None:
                manifest['excluded'].append({'date': day, 'symbol': sym, 'expiry': exp, 'reason': 'Missing dated contract lot size'})
                continue
            payload = {'schema': 1, 'symbol': sym, 'date': day, 'expiry': exp, 'lot': lot,
                       'hvAsOf': prior, 'hv10': realised_vol(closes[sym], prior, 10) if prior else None,
                       'hv30': realised_vol(closes[sym], prior, 30) if prior else None,
                       'previousClose': prev, 'rates': rates(day, exchange='BSE' if sym == 'SENSEX' else 'NSE'),
                       'points': points}
            sessions.setdefault(sym, {})[exp] = payload
        for sym, by_expiry in sessions.items():
            default = defaults.get(sym)
            payload = by_expiry.pop(default if default in by_expiry else min(by_expiry))
            points = payload['points']
            if by_expiry:
                payload['otherExpiries'] = by_expiry
            content = json.dumps(payload, separators=(',', ':'), allow_nan=False).encode()
            name = f'{sym}-{day}.json'
            (output/name).write_bytes(content)
            manifest['sessions'].append({'symbol': sym, 'date': day, 'file': name, 'points': len(points),
                                         'first': points[0]['at'], 'last': points[-1]['at'],
                                         'sha256': hashlib.sha256(content).hexdigest()})
        if bad:
            manifest['excluded'].append({'date': day, 'unreadableCaptures': bad})
        print(day, {s: len(p) for s, p in snapshots.items()}, flush=True)
    (output/'manifest.json').write_text(json.dumps(manifest, separators=(',', ':')), encoding='utf-8')
    print('Published', len(manifest['sessions']), 'symbol sessions', flush=True)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--archive', type=Path, default=Path(DEFAULT_ARCHIVE))
    parser.add_argument('--output', type=Path, default=ROOT/'archive'/'backtest'/'replay')
    parser.add_argument('--indices', nargs='+', choices=SUPPORTED_INDICES, default=PRIMARY)
    parser.add_argument('--candles', help='Published daily-candle-history.json')
    parser.add_argument('--research', help='Published index-research.json')
    args = parser.parse_args()
    build(args.archive, args.output, symbols=args.indices,
          closes=published_closes(args.indices, args.candles, args.research))
