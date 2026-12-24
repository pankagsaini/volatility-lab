"""Validate quote clocks and contract identities before accepting a backup book.

A market quote with no executable spread is still market evidence. Its last
trade is not a quote timestamp, and a receipt by itself cannot establish a fill.
"""
from datetime import datetime
import gzip
import json
from io import BytesIO
from math import isfinite
import zlib

VIX = 'NSE_INDEX|India VIX'
MINUTE = 60_000


def front_retry(row, first_received):
    """The D1 writer retries only a front leg after its original full chain.

    Never apply this clock to an independent Google capture or to the
    original compact observation. See operations/iv-backup/capture.mjs.
    """
    slot, start, end = row['minute'], row['requested_ms'], row['received_ms']
    return (all(type(x) is int for x in (slot, first_received, start, end))
            and slot % MINUTE == 0 and slot <= first_received
            and max(slot + 12_000, first_received + 1_200) <= start <= end < slot + MINUTE
            and start + 9_000 < slot + MINUTE)


SOURCE = 'Upstox /v2/market-quote/quotes'
ERRORS = (KeyError, IndexError, ValueError, AttributeError, TypeError, OSError, EOFError, zlib.error, OverflowError)


def require(ok):
    if not ok:
        raise ValueError('Invalid market quote evidence')


def millis(t):
    if str(t).isdigit() and len(str(t)) == 13:
        return int(t)
    value = datetime.fromisoformat(t)
    require(value.tzinfo is not None)
    return round(value.timestamp() * 1000)


def fresh(t, slot, received, checked):
    try:
        stamp = millis(t)
        return (slot <= stamp <= min(checked, received+350)
                and slot <= received <= checked < slot+MINUTE)
    except ERRORS:
        return False


def positive(v):
    return type(v) in (int, float) and isfinite(v) and v > 0


def two_sided(q):
    try:
        bid, ask = q['depth']['buy'][0], q['depth']['sell'][0]
        return (positive(bid['quantity']) and positive(ask['quantity']) and
                positive(bid['price']) and positive(ask['price']) and ask['price'] > bid['price'])
    except ERRORS:
        return False


def legs(rows):
    return {(r['strike_price'], kind): r[side]['instrument_key'] for r in rows
            for side, kind in [('call_options', 'CE'), ('put_options', 'PE')] if (r.get(side) or {}).get('instrument_key')}


class Original(dict):
    """Keep only contract identities and coverage flags while streaming raw files."""
    def __init__(self):
        super().__init__()
        self.books = set()
        self.grids = {}
        self.futures = {}
        self.no_price = {}

    def option_books(self, key, sym, rec, atm):
        slot, _ = key
        rows = sorted(rec['data'], key=lambda r: r['strike_price'])
        self.grids[key] = legs(rows)
        received = millis(rec['retrieved_at'])
        center = next(i for i, row in enumerate(rows) if row['strike_price'] == atm)
        chosen = {j for n in (0, 1, 2, 3, 4, 5, 7, 10) for j in (center+n, center-n) if 0 <= j < len(rows)}
        if sym in ('NIFTY', 'BANKNIFTY'):
            step = 50 if sym == 'NIFTY' else 100
            rounded = int(rows[0]['underlying_spot_price']/step + .5)*step
            chosen = {i for i, row in enumerate(rows) if abs(row['strike_price']-rounded)/step in (0, 1, 2, 3, 4, 5, 7, 10)}
        for i, row in enumerate(rows):
            for side in ('call_options', 'put_options'):
                md = ((row.get(side) or {}).get('market_data') or {})
                if i not in chosen and 'quote_source' not in md and row['strike_price'] != rec.get('straddle_anchor_strike'):
                    continue
                if md.get('quote_source') != SOURCE or not fresh(md.get('quote_timestamp'), slot, received, received):
                    return
        self.books.add(key)

    def reference(self, doc, sym, underlying):
        rec, = (r for r in doc['records'] if r.get('label') == 'quotes')
        received = millis(rec['retrieved_at'])
        slot = received // MINUTE * MINUTE
        rows = doc['catalogue']['indices'][sym]['futures']
        paired = {r['expiry']: r['instrument_key'] for r in rows}
        require(len(rows) == len(paired) and paired)
        self.futures[slot] = paired
        keys = {underlying, VIX, *paired.values()}
        by_key = {q['instrument_token']: q for q in rec['data'].values() if q.get('instrument_token') in keys}
        if all(k in by_key and fresh(by_key[k].get('timestamp'), slot, received, received) for k in keys):
            if all(positive(by_key[k].get('last_price')) for k in (underlying, VIX)):
                self.books.add((slot, 'reference'))
                self.no_price[slot] = [exp for exp, k in paired.items() if not positive(by_key[k].get('last_price'))]


def decode(row, sym, underlying, grid, futures):
    """Read a compressed response, verifying every key, side, strike and clock."""
    t, label = row['minute'], row['label']
    require(row['symbol'] == sym and t % MINUTE == 0)
    with gzip.GzipFile(fileobj=BytesIO(bytes.fromhex(row.pop('body')))) as f:
        raw = f.read(4_000_001)
    require(len(raw) <= 4_000_000)
    payload = json.loads(raw)
    contracts, quotes, batches = payload['contracts'], payload['quotes'], payload['batches']
    expected = {c[0] for c in contracts}
    require(0 < len(expected) == len(contracts) == row['expected'] <= 500)
    require(isinstance(quotes, dict) and set(quotes) <= expected and len(quotes) == row['received'])
    require(len(batches) in (1, 2) and batches[0][0] == row['requested_ms'] and batches[-1][1] == row['received_ms'])
    available, priced = set(), set()
    offset, prior = 0, t
    for batch in batches:
        start, received, count = batch[:3]
        checked = batch[3] if len(batch) == 4 else received
        require(prior <= start <= received <= checked < t+MINUTE and 1 <= count <= 250)
        prior = checked
        for token, kind, exp, strike in contracts[offset:offset+count]:
            if label == 'reference':
                allowed = {'VIX': VIX, 'INDEX': underlying, 'FUT': futures.get(exp)}
                require(token and token == allowed[kind] and strike is None and (exp is None) == (kind != 'FUT'))
            else:
                require(kind in ('CE', 'PE') and exp == label and token and grid.get((strike, kind)) == token)
            if token not in quotes:
                continue
            q = quotes[token]
            require(q['instrument_token'] == token)
            if fresh(q.get('timestamp'), t, received, checked):
                available.add(token)
                if two_sided(q):
                    priced.add(token)
        offset += count
    require(offset == len(expected) and len(available) == row['fresh'] and len(priced) == row['usable'])
    no_price = []
    if label == 'reference':
        require(futures and expected == {underlying, VIX, *futures.values()})
        no_price = [exp for exp, k in futures.items() if k not in available or not positive(quotes[k].get('last_price'))]
        finished = available == expected and all(positive(quotes[k].get('last_price')) for k in (underlying, VIX))
    else:
        pairs = {(strike, kind) for _, kind, _, strike in contracts}
        require(len(pairs) == len(contracts) and all((strike, 'CE') in pairs and (strike, 'PE') in pairs for strike, _ in pairs))
        finished = available == expected
    return dict(row, source=SOURCE, kind='reference' if label == 'reference' else 'option_books',
                complete=finished, unpriced_futures=no_price, available_ms=prior, fresh_keys=sorted(available),
                two_sided_keys=sorted(priced), **payload)


def recover(db, sym, underlying, day, slots, cutoff, expected, native, recovered, ranges):
    raw = db.read(sym, 'SELECT data FROM daily WHERE id=?', ['futures/'+day])
    catalogue = json.loads(raw[0]['data']) if raw else []
    required = expected | {(t, 'reference') for t in slots}
    originals = getattr(native, 'books', set()) & required
    no_price = {t: exps for t, exps in getattr(native, 'no_price', {}).items() if t in slots}
    for t, label in list(originals):
        if label == 'reference':
            expected_futures = {exp: key for key, kind, exp, _ in catalogue
                                if kind == 'FUT' and (exp > day or (exp == day and t < cutoff))}
            if expected_futures and native.futures[t] != expected_futures:
                originals.discard((t, label))
    buffer = 'EOD_'+sym
    inventory = db.read(buffer, 'SELECT minute,label,expected,received,fresh FROM books WHERE minute BETWEEN ? AND ?',
                        [min(slots), max(slots)])
    saved = {(r['minute'], r['label']) for r in inventory}
    good = {(r['minute'], r['label']) for r in inventory if r['fresh'] == r['received'] == r['expected']}
    wanted = sorted((required - originals) & saved)
    grids = dict(getattr(native, 'grids', {}))
    grids.update({(r['minute'], r['expiry']): legs(r['chain']) for r in recovered if r['kind'] == 'chain'})
    packs, restored, invalid = [], set(), 0
    for i in range(0, len(wanted), 24):
        batch = wanted[i:i+24]
        marks = ','.join(['(?,?)']*len(batch))
        rows = db.read(buffer, 'SELECT minute,label,symbol,requested_ms,received_ms,expected,received,fresh,usable,'
                      'hex(payload) AS body FROM books WHERE (minute,label) IN (VALUES '+marks+') ORDER BY minute,label',
                       [k for p in batch for k in p])
        for row in rows:
            try:
                t, label = row['minute'], row['label']
                require((t, label) in batch)
                futures = {expiry: token for token, kind, expiry, strike in catalogue
                           if kind == 'FUT' and (expiry > day or (expiry == day and t < cutoff))}
                if label == 'reference':
                    actual = getattr(native, 'futures', {}).get(t, {})
                    require(all(futures.get(exp) == key for exp, key in actual.items() if exp > day or t < cutoff))
                entry = decode(row, sym, underlying, grids.get((t, label), {}), futures)
                packs.append(entry)
                if entry['complete']:
                    restored.add((t, label))
                    if label == 'reference':
                        no_price[t] = entry['unpriced_futures']
            except ERRORS:
                invalid += 1
    missing = required - originals - restored
    missing_futures = {t for t, label in missing if label == 'reference'}
    missing_books = {t for t, label in missing if label != 'reference'}
    absent = sorted({e for values in no_price.values() for e in values})
    return dict(unpricedFutures={e: ranges({t for t, exps in no_price.items() if e in exps}) for e in absent},
                recoveredQuoteGroups=len(restored), recoveredReferences=sum(e == 'reference' for t, e in restored),
                recoveredTwoSidedBooks=sum(len(p['two_sided_keys']) for p in packs),
                rejectedQuoteGroups=invalid, missingReferenceMinutes=ranges(missing_futures),
                missingOptionBookMinutes=ranges(missing_books),
                missingBackupQuotes=ranges({t for t, e in required - good}),
                completeSnapshotMinutes=len(slots - missing_books - missing_futures -
                                            {t for t, e in expected-native.keys() if (t, e) not in grids})), packs
