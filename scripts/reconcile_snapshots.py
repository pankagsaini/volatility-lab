"""Reconcile complete IST session minutes. Writes verified private supplements only."""
import argparse
from collections import defaultdict
from datetime import date, datetime, time, timedelta
import gzip
import hashlib
from io import BytesIO
import json
import math
import os
from pathlib import Path
import re
from tempfile import TemporaryDirectory
import time as clock
import tomllib
import zlib

import requests

from scripts import contract_reference, snapshot_books, recovery_evidence
from scripts.replay_capture_source import fetch_captures, session_sources
from scripts.update_session_archive import GROUPS, IST, ROOT, exchange_windows
from scripts.import_replay_sessions import minute_ranges

START = "2026-12-15"
KEYS = {"NIFTY": "NSE_INDEX|Nifty 50", "BANKNIFTY": "NSE_INDEX|Nifty Bank",
        "SENSEX": "BSE_INDEX|SENSEX", "FINNIFTY": "NSE_INDEX|Nifty Fin Service",
        "MIDCPNIFTY": "NSE_INDEX|NIFTY MID SELECT"}
SIDES = ("call_options", "put_options")
MIN = 60000


def check(ok):
    if not ok:
        raise ValueError("Invalid snapshot evidence")


def positive(n):
    return type(n) in (float, int) and math.isfinite(n) and n > 0


def as_time(ms):
    return datetime.fromtimestamp(ms / 1000, IST)


def minute(dt):
    return int(dt.timestamp() // 60) * MIN


def ranges(ms):
    return minute_ranges({as_time(t) for t in ms})


def unzip(raw):
    with gzip.GzipFile(fileobj=BytesIO(raw)) as stream:
        value = stream.read(40_000_001)
    check(len(value) <= 40_000_000)
    return json.loads(value)


def calendar(periods, until):
    slots = set()
    for i, (start, end) in enumerate(periods):
        limit = minute(end) + (MIN if i == len(periods)-1 else 0)
        slots.update(range(minute(start), min(until, limit), MIN))
    start, end = periods[0][0], periods[-1][1]
    cutoff = min(end, start.replace(hour=15, minute=30)) if start.time() == time(9, 15) else end
    return slots, minute(cutoff)


def contract_check(sym, c, p):
    prefix = 'BSE_FO|' if sym == 'SENSEX' else 'NSE_FO|'
    check(isinstance(c, str) and isinstance(p, str) and c != p and c.startswith(prefix) and p.startswith(prefix))


def atm_strike(strikes, spot):
    """Share the dashboard's exact strike / contiguous bracket rule."""
    grid = sorted(strikes)
    check(positive(spot) and grid and grid[0] <= spot <= grid[-1])
    if spot in grid:
        return spot
    hi = next(i for i, k in enumerate(grid) if k > spot)
    check(grid[hi] - grid[hi-1] == min(b-a for a, b in zip(grid, grid[1:])))
    return min(grid[hi-1:hi+1], key=lambda v: (abs(v - spot), v))


def centre_row(sym, expiry, rows, *, day=None):
    check(isinstance(rows, list) and rows)
    spot = rows[0]['underlying_spot_price']
    check(positive(spot))
    grid = {}
    seen = set()
    prefix = 'BSE_FO|' if sym == 'SENSEX' else 'NSE_FO|'
    for row in rows:
        k = row['strike_price']
        check(row['underlying_key'] == KEYS[sym] and row['expiry'] == expiry and
              positive(k) and k not in grid and positive(row.get('underlying_spot_price'))
              and row['underlying_spot_price'] == spot)
        for side in SIDES:
            leg = row.get(side)
            if not leg:
                continue
            token = leg.get('instrument_key')
            check(isinstance(token, str) and token.startswith(prefix) and len(token) > len(prefix)
                  and '|' not in token[len(prefix):] and not any(c.isspace() for c in token) and token not in seen)
            seen.add(token)
        grid[k] = row
    expected = contract_reference.listed_atm(day, sym, expiry, spot)
    if expected is not None:
        check(expected == min(grid, key=lambda k: (abs(k - spot), k)))
        return grid[expected]
    return grid[atm_strike(grid, spot)]


def inspect_chain(sym, expiry, rows, *, day=None):
    """Return actual nearest strike and side IDs. Zero IV is a quality gap, not a missing file."""
    row = centre_row(sym, expiry, rows, day=day)
    k = row['strike_price']
    pair = [row[s] for s in SIDES]
    keys = [s['instrument_key'] for s in pair]
    contract_check(sym, *keys)
    check_pair(day, sym, expiry, k, *keys)
    for side in pair:
        check(isinstance(side.get('market_data'), dict) and isinstance(side.get('option_greeks'), dict))
    return (k, *keys), all(positive(s['option_greeks'].get('iv')) for s in pair)


def check_pair(day, sym, expiry, strike, call, put):
    reference = contract_reference.current.get()
    for side, token in (("CE", call), ("PE", put)):
        contract_reference.verify_leg(reference, day, token, sym, expiry, strike, side)


BAD = (KeyError, IndexError, TypeError, ValueError, AttributeError, OSError, zlib.error, EOFError, OverflowError)


def recorded_atm(symbol, expiry, rows, *, day=None):
    """Withhold the historical mark when its ATM cannot be reconstructed."""
    try:
        # The end-of-day writer binds one exact session for its chart helpers.
        # Offline historical readers without a directory retain their legacy checks.
        if day is None and contract_reference.current.get() is not None:
            day = contract_reference.current.get()["day"]
        key, _ = inspect_chain(symbol, expiry, rows, day=day)
        return next(row for row in rows if row['strike_price'] == key[0])
    except BAD:
        return None


def scan_google(doc, day, group, native):
    check(doc['provider'] == 'Upstox' and doc['day'] == day and doc['mode'] == 'snapshot'
          and doc['status'] in ('complete', 'partial') and (doc.get('feed') == 'index-pilot') == (group == 'secondary'))
    check(isinstance(doc['records'], list))
    for sym in GROUPS[group]:
        if isinstance(native.get(sym), snapshot_books.Original):
            try:
                native[sym].reference(doc, sym, KEYS[sym])
            except BAD:
                pass
    for rec in doc['records']:
        try:
            sym, _, exp = rec['label'].partition('|')
            if sym not in GROUPS[group]:
                continue
            dt = datetime.fromisoformat(rec.get('chain_retrieved_at') or rec['retrieved_at'])
            check(dt.tzinfo is not None and dt.astimezone(IST).date().isoformat() == day)
            check(exp >= day and exp in doc['catalogue']['indices'][sym]['option_expiries'])
            info = inspect_chain(sym, exp, rec['data'], day=day)
            key = (minute(dt), exp)
            if key not in native[sym] or info[1]:
                native[sym][key] = info
                if isinstance(native[sym], snapshot_books.Original):
                    native[sym].option_books(key, sym, rec, info[0][0])
        except BAD:
            continue


def native_inventory(group, day, directory):
    native = {sym: snapshot_books.Original() for sym in GROUPS[group]}
    from scripts import primary_archive
    for data in native.values():
        data.paths, data.spec = {}, {}
    rejected = 0
    with session_sources((group,)) as sources:
        reader = sources[group]
        files = reader.inventory(day, day).get(day, [])
        fingerprint = recovery_evidence.inventory(day, group, files)
        for data in native.values():
            data.inventory = fingerprint
        for i in range(0, len(files), 32):
            batch = files[i:i+32]
            try:
                paths = fetch_captures(reader, day, directory, batch)
            except (OSError, RuntimeError, ValueError):
                paths = []
                for item in batch:
                    try:
                        paths.extend(fetch_captures(reader, day, directory, [item]))
                    except (OSError, RuntimeError, ValueError):
                        rejected += 1
            for path in paths:
                try:
                    doc = unzip(path.read_bytes())
                    if primary_archive.enabled(day):
                        primary_archive.original(doc, path, group, native, day)
                    else:
                        scan_google(doc, day, group, native)
                except BAD:
                    rejected += 1
    return native, rejected


class D1:
    def __init__(self):
        account = os.environ['VL_D1_ACCOUNT_ID'].strip()
        check(re.fullmatch(r'[a-fA-F0-9]{32}', account))
        self.base = f'https://api.cloudflare.com/client/v4/accounts/{account}/d1/database/'
        self.auth = {'Authorization': 'Bearer ' + os.environ['VL_D1_READ_TOKEN'].strip()}
        cfg = tomllib.loads((ROOT / 'operations/iv-backup/wrangler.toml').read_text())
        listed = requests.get(self.base.rstrip('/'), headers=self.auth, timeout=(8, 25), allow_redirects=False)
        check(listed.status_code == 200)
        names = {item['name']: item['uuid'] for item in listed.json()['result']}
        self.ids = {row['binding']: names[row['database_name']] for row in cfg['d1_databases']}
        self.sizes = {}

    def read(self, name, sql, params=()):
        check(sql.startswith('SELECT ') and re.fullmatch('[0-9a-f-]{36}', self.ids[name]))
        for attempt in range(4):
            try:
                r = requests.post(self.base+self.ids[name]+'/query', headers=self.auth,
                                  json={'sql': sql, 'params': list(params)}, allow_redirects=False, timeout=(8, 60))
                if r.status_code not in (429, 500, 502, 503, 504):
                    if r.status_code != 200:
                        raise RuntimeError(f'D1 read HTTP {r.status_code}')
                    result = r.json()['result'][0]
                    check(result['success'])
                    self.sizes[name] = int(result['meta']['size_after'])
                    return result['results']
            except requests.RequestException:
                pass
            clock.sleep(2 ** attempt)
        raise RuntimeError("D1 read interrupted")

    def catalogue(self, sym, day):
        rows = self.read(sym, 'SELECT data FROM daily WHERE id IN (?,?) ORDER BY length(id) DESC', ['listed/'+day, day])
        if not rows:
            return []
        dates = json.loads(rows[0]['data'])
        check(dates and dates == sorted(set(dates)) and all(date.fromisoformat(d).isoformat() == d and d >= day for d in dates))
        return dates

    def coverage(self, sym, slots):
        sql = 'SELECT minute,expiry FROM {} WHERE minute BETWEEN ? AND ?'
        return {name: {(r['minute'], r['expiry']) for r in self.read(db, sql.format(name), [min(slots), max(slots)])}
                for db, name in ((sym, 'iv'), ('EOD_'+sym, 'chains'))}

    def fetch(self, sym, wanted, full):
        # Bound both SQL parameter count and REST response size. Never fetch an entire healthy session.
        keys = sorted(wanted)
        step = 24 if full else 45
        select = ('minute,expiry,symbol,requested_ms,received_ms,hex(payload) AS body FROM chains' if full else '* FROM iv')
        for i in range(0, len(keys), step):
            subset = keys[i:i+step]
            match = ','.join(['(?,?)'] * len(subset))
            sql = f'SELECT {select} WHERE (minute,expiry) IN (VALUES {match}) ORDER BY minute,expiry'
            for r in self.read(('EOD_' if full else '') + sym, sql, [v for k in subset for v in k]):
                check((r['minute'], r['expiry']) in subset)
                yield r


def validate(row, sym, full):
    key = row['minute'], row['expiry']
    check(row['symbol'] == sym and key[0] <= row['requested_ms'] <= row['received_ms'] < key[0]+MIN)
    if full:
        rows = unzip(bytes.fromhex(row.pop('body')))
        details = inspect_chain(sym, key[1], rows, day=as_time(key[0]).date().isoformat())
        row['chain'] = rows
        return details
    contract_check(sym, row['call_key'], row['put_key'])
    check_pair(as_time(key[0]).date().isoformat(), sym, key[1], row['atm'], row['call_key'], row['put_key'])
    grid = json.loads(row['strikes']) if isinstance(row['strikes'], str) else row['strikes']
    check(0 < len(grid) <= 41 and positive(row['spot']))
    prior = 0
    for k, c, p in grid:
        check(positive(k) and k > prior and all(x is None or positive(x) for x in (c, p)))
        prior = k
    expected = contract_reference.listed_atm(as_time(key[0]).date().isoformat(), sym, key[1], row['spot'])
    k = expected if expected is not None else atm_strike([r[0] for r in grid], row['spot'])
    check(k == row['atm'] == min((r[0] for r in grid), key=lambda v: (abs(v-row['spot']), v)))
    center = next(r for r in grid if r[0] == k)
    check(center == [row['atm'], row['call_iv'], row['put_iv']])
    row['strikes'] = grid
    return (row['atm'], row['call_key'], row['put_key']), all(positive(v) for v in center[1:])

def reconcile(sym, day, periods, until, native, db):
    slots, cutoff = calendar(periods, until)
    check(slots)
    dates = sorted(set(db.catalogue(sym, day)) | {e for t, e in native if t in slots})
    demand = {t: [d for d in dates if d > day or (d == day and t < cutoff)] for t in slots}
    check(all(demand.values()))
    expected = {(t, exp) for t, ds in demand.items() for exp in ds}
    near = {(t, exp) for t, ds in demand.items() for exp in ds[:2]}
    front = {(t, ds[0]) for t, ds in demand.items()}
    missing = expected - native.keys()
    inventory = db.coverage(sym, slots)
    backfilled, extras, rejected = {}, [], 0
    # When an original exists with zero ATM IV, accept another observation
    # only for exactly the same contract and keep both timestamps distinct.
    iv_gaps = {k for k in near & native.keys() if not native[k][1]}
    unpriced_chains, invalid_chains = {}, set()
    for full, table in [(True, 'chains'), (False, 'iv')]:
        candidates = missing if full else ((missing & near) | iv_gaps)
        wanted = (candidates & inventory[table]) - backfilled.keys()
        if not full:
            wanted |= unpriced_chains.keys() & inventory[table]
            wanted -= invalid_chains
        pending = set(wanted)
        for row in db.fetch(sym, wanted, full):
            key = row['minute'], row['expiry']
            try:
                check(key in pending)
                pending.remove(key)
                identity, valid = validate(row, sym, full)
                # A later complete IV pair may supplement the original chain.
                # Neither its contract nor its receipt time may be substituted.
                if key in unpriced_chains:
                    original, received = unpriced_chains[key]
                    if (key not in front or not valid or identity != original
                            or not snapshot_books.front_retry(row, received)):
                        continue
                if key in iv_gaps and (not valid or identity != native[key][0]):
                    continue
            except BAD:
                rejected += 1
                if full:
                    invalid_chains.add(key)
                continue
            if full and not valid and key in near:
                unpriced_chains[key] = identity, row['received_ms']
            supplement = not full and (key in iv_gaps or key in unpriced_chains)
            backfilled[key] = (full or key in unpriced_chains, valid)
            extras.append(dict(row, kind='chain' if full else 'iv', reason='unpriced' if supplement else 'absent'))
    complete = {k for k, v in backfilled.items() if v[0]}
    usable = {k for k, v in backfilled.items() if v[1]} | {k for k in expected & native.keys() if native[k][1]}
    gaps = {t for t, e in missing}
    partial = {t for t, e in missing - complete}
    unpriced = {t for t, e in front - usable}
    no_record = {t for t, e in front - native.keys() - backfilled.keys()}
    missed_backup = {t for t, e in expected - inventory['chains']}
    missed_iv = {t for t, e in near - inventory['iv']}
    report = dict(expectedMinutes=len(slots), expectedChains=len(expected), googleMissingChains=len(missing),
                  missingGoogleMinutes=ranges(gaps), restoredChainMinutes=len(gaps-partial),
                  restoredGoogleGaps=ranges(gaps-partial),
                  recoveredChains=len(complete), ivOnlyRecords=len(extras)-len(complete),
                  recoveredFrontPairs=len((front & usable) & backfilled.keys()),
                  frontAvailable=len(slots-unpriced), missingFrontIV=ranges(unpriced),
                  missingFrontSnapshot=ranges(no_record), incompleteChains=ranges(partial),
                  nextUnavailable=len((near-front)-usable), rejectedBackupRecords=rejected,
                  missingBackupChains=ranges(missed_backup), missingBackupIVReceipts=ranges(missed_iv))
    extras.sort(key=lambda r: (r['minute'], r['expiry']))
    try:
        books, supplements = snapshot_books.recover(db, sym, KEYS[sym], day, slots, cutoff, expected,
                                                   native, extras, ranges)
        report.update(books)
        extras.extend(supplements)
    except (KeyError, ValueError, RuntimeError, OSError, TypeError) as exc:
        # Preserve verified chains even if an independent quote read fails.
        report['quoteReadError'] = type(exc).__name__
    return report, extras


def encode(data):
    return json.dumps(data, sort_keys=True, separators=(',', ':'), allow_nan=False).encode()


class Archive:
    """Content-addressed, private recovery packs. Never update a Google snapshot."""
    def __init__(self, path):
        from scripts.guarded_archive import GuardedArchive
        from scripts.archive_access import backup_credentials
        self.path = path
        self.mirror = GuardedArchive(os.environ['DHAN_STAGING_FOLDER_ID'], path, backup_credentials(),
                                  history_name='upstox-eod-recovery')
        self.folder = self.mirror.history_id
        permissions = self.mirror.service.permissions().list(fileId=self.folder, fields='permissions(type)').execute()
        check(permissions['permissions'] and all(p['type'] == 'user' for p in permissions['permissions']))
        self.files = self.mirror._list_children(self.folder)

    def store(self, label, payload):
        data = gzip.compress(encode(payload), compresslevel=5, mtime=0)
        digest = hashlib.sha256(data).hexdigest()
        name = f'{label}-{digest}.json.gz'
        path = self.path / name
        path.write_bytes(data)
        item = self.files.get(name)
        if item is None:
            item = self.mirror._upload_file(self.folder, path, 'application/gzip', children=self.files)
            self.files[name] = item
        check(item['md5Checksum'] == hashlib.md5(data, usedforsecurity=False).hexdigest())
        verify = self.path / ('readback-' + label)
        self.mirror._download_file(item['id'], verify)
        check(hashlib.sha256(verify.read_bytes()).hexdigest() == digest)
        return name


# Public evidence run 52036381052. No blanket exception for a date or index.
# These digests cover the full protected rows, including timestamps and bytes.
_PROTECTED_DAY = minute(datetime(2026, 12, 21, tzinfo=IST))
_PROTECTED = {
    "EOD_NIFTY": {
        "chains": (126, "ddd695ada4e18acd24d2563e7aa369f3a4df782d99148bf3fefa05312b65b184"),
        "books": (10, "43dd6e4e62ee34662b4e4d0d0f96daf0a860b8c198a04288141b9ef18421dc30"),
    },
    "EOD_SENSEX": {
        "books": (20, "3e0748a2b8a0ed7be805d80a223a46e5c18796693091f864c61e8ca6a7ce2fd3"),
    },
    "EOD_BANKNIFTY": {
        "chains": (3, "e9a74d704352f34a2283b002bd622b072b6be43b02692782a0209d310f083326"),
        "books": (4, "0b3bb62872cb1a031dbaa06385d70d409a1c309dded5689ad06f2595ab8880bf"),
    },
    "EOD_FINNIFTY": {
        "chains": (3, "b3561e75e918f1fa3a4bbdb18dad07040e72fa8c12ffd25b028a40e206af751b"),
        "books": (12, "b1b50542a926fc2c8d4cdc568fc8a6db74a957ac754cb5369d92905d975d458b"),
    },
    "EOD_MIDCPNIFTY": {
        "books": (5, "22fd1eea0a00e188ab6bb00308a3169fd452f745476fc78701b7aa48a10fb22e"),
    },
}


def after_protected(db, name, table, candidate):
    """Skip only an exact, complete, unchanged protected set. Keep looking for late rows."""
    count, digest = _PROTECTED.get(name, {}).get(table, (0, None))
    if not count or candidate < _PROTECTED_DAY:
        return candidate
    end = _PROTECTED_DAY + 86400000
    if candidate >= end:
        return None
    key = {"chains": "expiry", "books": "label"}[table]
    extra = ",expected,received,fresh,usable" if table == "books" else ""
    rows = db.read(name, f"SELECT minute,{key},symbol,requested_ms,received_ms{extra},"
                   f"hex(payload) AS protected_body FROM {table} WHERE minute>=? AND minute<? "
                   f"ORDER BY minute,{key} LIMIT ?", [_PROTECTED_DAY, end, count + 1])
    if len(rows) > count:
        return candidate
    raw = json.dumps([dict(row) for row in rows], sort_keys=True, separators=(",", ":"),
                     ensure_ascii=False, allow_nan=False).encode()
    if len(rows) != count or hashlib.sha256(raw).hexdigest() != digest:
        return None
    following = db.read(name, f"SELECT minute FROM {table} WHERE minute>=? ORDER BY minute LIMIT 1", [end])
    return following[0]["minute"] if following else None


def staging_status(db, name, start):
    """Separate protected pre-export rows from overdue sealed staging. Only indexed seeks."""
    from scripts.primary_archive import START as first_export
    floor = minute(datetime.fromisoformat(first_export).replace(tzinfo=IST))
    oldest = db.read(name, "SELECT (SELECT minute FROM chains ORDER BY minute LIMIT 1) AS chains, "
                           "(SELECT minute FROM books ORDER BY minute LIMIT 1) AS books, "
                           "(SELECT minute FROM chains WHERE minute>=? ORDER BY minute LIMIT 1) AS sealedChains, "
                           "(SELECT minute FROM books WHERE minute>=? ORDER BY minute LIMIT 1) AS sealedBooks",
                     [floor, floor])[0]
    for key in ("chains", "books"):
        first = oldest[key]
        if type(first) is not int or first <= 0 or first % MIN:
            return "unverified"
        candidate = oldest["sealed" + key.title()]
        if (type(candidate) is not int or candidate % MIN or candidate < floor or candidate < first
                or (first >= floor and candidate != first) or candidate >= start + 86400000):
            return "unverified"
        if start - 5*86400000 > _PROTECTED_DAY:
            candidate = after_protected(db, name, key, candidate)
            if type(candidate) is not int or candidate % MIN or candidate >= start + 86400000:
                return "unverified"
        if candidate < start - 5*86400000:
            return "overdue"
    return "protected legacy rows" if min(oldest["chains"], oldest["books"]) < floor else "current"


def capacity(report, root, service, db, archive=None):
    """Post-close only. Keep quota values private and never gate a write on a forecast."""
    from scripts import archive_capacity as storage
    estimates = report["capacity"] = {}
    warnings = []
    day = report["day"]
    prior = {}
    if archive is not None:
        try:
            prior = storage.previous(archive, day)
            if not storage.compare_day(day, prior):
                warnings.append("No recent private storage baseline. Verify growth after the next session.")
        except Exception:
            warnings.append("Prior storage baseline unavailable. Check private report integrity.")
    try:
        exports = [report["indices"][s]["exportBytes"] for s in KEYS]
        originals = [sum(f.stat().st_size for f in (root / g).rglob("*.json.gz")) for g in GROUPS]
        packs = sum(f.stat().st_size for f in root.glob(day+"-*.json.gz"))
        check(min(*exports, *originals, packs) > 0)
        daily = sum(exports) + sum(originals) + packs
        quota = service.about().get(fields="storageQuota(limit,usage)").execute()["storageQuota"]
        warnings.extend(storage.drive(estimates, quota, daily, prior))
    except Exception:
        warnings.append("Drive annual headroom unverified. Check quota and session inventory.")
    start = minute(datetime.fromisoformat(day).replace(tzinfo=IST))
    total = 0
    for sym in KEYS:
        try:
            name = "EOD_"+sym
            status = staging_status(db, name, start)
            report.setdefault("staging", {})[sym] = status
            if status in ("unverified", "overdue"):
                warnings.append(f"{sym} D1 staging retention {status}.")
            elif status == "protected legacy rows":
                write_summary(f"{sym} has protected rows before the first sealed export. Included in storage totals.")
            sample = storage.measure(root/sym, day, sym)
            row, alerts = storage.project(sym, db.sizes[sym], db.sizes[name], sample, prior.get(sym, {}))
            estimates[sym] = row
            total += row["ivYearBytes"] + row["rollingBytes"]
            warnings.extend(alerts)
        except Exception:
            warnings.append(f"{sym} D1 annual or rolling storage projection unavailable.")
    if all(sym in estimates for sym in KEYS):
        estimates["projectedAccountBytes"] = total
        if total >= storage.ACCOUNT_BYTES:
            warnings.append("Projected D1 allocation reaches the free account limit.")
    return warnings


def write_summary(line):
    print(line, flush=True)
    if os.getenv('GITHUB_STEP_SUMMARY'):
        with open(os.environ['GITHUB_STEP_SUMMARY'], 'a', encoding='utf-8') as stream:
            print(line, file=stream)


def isolated_gap(report, windows, *, repeat=False):
    """One isolated observation, or two separated gaps for notification only."""
    if (report.get("source") != "cloudflare" or report.get("through") is not None
            or set(report.get("primaryMarks", {})) != set(KEYS) or set(report.get("indices", {})) != set(KEYS)):
        return None
    gap = None
    day = report["day"]
    packs = []
    for sym in sorted(KEYS):
        row = report["indices"][sym]
        for key, label in (("verifiedArchive", "verified"), ("primaryPack", "desk")):
            name = row.get(key, "")
            if not re.fullmatch(rf"{day}-{sym}-{label}-[a-f0-9]{{64}}\.json\.gz", name):
                return None
            packs.append(name)
        if any(row.get(k) for k in (
            "incompleteChains", "missingBackupChains", "missingBackupIVReceipts", "missingReferenceMinutes",
            "missingOptionBookMinutes", "missingBackupQuotes", "rejectedQuoteGroups", "rejectedBackupRecords",
            "quoteReadError", "catalogueOmissions", "unconfirmedExpiries", "pendingListingChanges",
            "priorCatalogueUnavailable")):
            return None
        periods = windows["BFO" if sym == "SENSEX" else "NFO"]
        opened, closed = periods[0][0], periods[-1][1]
        slots, _ = calendar(periods, minute(closed) + MIN)
        total = row.get("expectedMinutes")
        front = row.get("frontAvailable")
        complete = row.get("completeSnapshotMinutes")
        if (any(type(v) is not int for v in (total, front, complete))
                or total != len(slots) or total <= 0 or front != complete):
            return None
        missing = row.get("missingFrontIV", [])
        if front == total and not missing:
            continue
        if (gap or total < 100 or not isinstance(missing, list)
                or not 1 <= len(missing) <= (2 if repeat else 1) or front != total - len(missing)
                or not all(isinstance(m, str) and re.fullmatch(r"\d\d:\d\d", m) for m in missing)):
            return None
        protected = max(opened, min(closed - timedelta(minutes=15), closed.replace(hour=15, minute=15)))
        allowed = slots - {minute(opened), minute(closed), minute(protected)}
        clocks = {as_time(t).strftime("%H:%M"): t for t in allowed}
        if any(m not in clocks for m in missing):
            return None
        if any(span[:5] <= m <= span[-5:] for m in missing for span in row.get("missingGoogleMinutes", [])):
            return None
        if len(missing) == 2 and clocks[missing[1]] - clocks[missing[0]] <= MIN:
            return None
        gap = sym, tuple(missing) if repeat else missing[0]
    return (gap, packs) if gap else None


def review_gap(report, archive, windows):
    """Require a matching earlier session report and identical immutable pack digests."""
    from scripts.archive_capacity import latest_report
    current = isolated_gap(report, windows, repeat=True)
    if not current:
        return False
    previous = latest_report(archive, report["day"], same_day=True)
    if not previous or isolated_gap(previous, windows, repeat=True) != current:
        return False
    (sym, clocks), _ = current
    report["recordedGaps"] = {sym: list(clocks)}
    write_summary(f"::warning::{report['day']} {sym} {', '.join(clocks)} IST front IV still unavailable on readback. "
                  "Excluded from research. No replacement or further automatic retry for this observation.")
    return True


def run(day, now, root, *, through=None, db=None, archive=None, source=native_inventory, windows=None):
    check(START <= date.fromisoformat(day).isoformat() == day <= now.date().isoformat())
    if windows is None:
        windows = exchange_windows(day)
    until = minute(now - timedelta(minutes=1))
    if through:
        check(re.fullmatch(r'\d\d:\d\d', through))
        until = minute(datetime.fromisoformat(day+'T'+through).replace(tzinfo=IST)) + MIN
        check(until <= minute(now - timedelta(minutes=1)))
    if not windows:
        from volatility_lab.core.market_calendar import session_window
        check(not session_window(day))
        write_summary('No scheduled session on '+day)
        return None
    if not through and until <= minute(max(periods[-1][1] for periods in windows.values())):
        write_summary('Session still open. Keeping prior findings for the next pass.')
        return None
    db = db or D1()
    archive = archive or Archive(root)
    from scripts import primary_archive
    primary = primary_archive.enabled(day) and not through
    marks = {}
    report = {'day': day, 'through': through, 'schema': 1, 'indices': {}}
    findings = []
    market_gaps = []
    fallback = []
    write_summary(f'## {day} IST · '+('through '+through if through else 'closed session'))
    write_summary('|Index|Minutes|Missing Google chains|Restored chains|IV-only records|Recovered front pairs|Valid front minutes|Recovered quote groups|Reference sets recovered|Complete minutes|')
    write_summary('|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|')
    for group, symbols in GROUPS.items():
        try:
            originals, rejected = source(group, day, root / group)
            fingerprint = getattr(next(iter(originals.values()), None), "inventory", None)
            if fingerprint:
                report.setdefault("inventory", {})[group] = fingerprint
            if rejected:
                findings.append(f'{day} {group} had {rejected} unreadable files.')
        except Exception as err:
            # Unknown inventory never means all slots are missing.
            findings.append(f'{day} {group} inventory unavailable ({type(err).__name__}).')
            if not primary:
                continue
            originals = {sym: snapshot_books.Original() for sym in symbols}
            for data in originals.values():
                data.paths, data.spec = {}, {}
        for sym in symbols:
            try:
                exchange = 'BFO' if sym == 'SENSEX' else 'NFO'
                if exchange not in windows:
                    findings.append(f'{day} {sym} has no verified exchange window.')
                    continue
                if primary:
                    try:
                        summary, marks[sym] = primary_archive.build(
                            sym, day, windows[exchange], until, originals[sym], db, archive, root)
                        rows = []
                    except Exception as exc:
                        import traceback
                        frame = traceback.extract_tb(exc.__traceback__)[-1]
                        findings.append(f'{day} {sym} primary pending ({type(exc).__name__} at '
                                        f'{Path(frame.filename).name}:{frame.lineno}). Running legacy recovery.')
                        summary, rows = reconcile(sym, day, windows[exchange], until, originals[sym], db)
                else:
                    summary, rows = reconcile(sym, day, windows[exchange], until, originals[sym], db)
                if rows:
                    summary['privatePack'] = archive.store(day+'-'+sym, {
                        'schema': 2, 'day': day, 'symbol': sym, 'source': 'Upstox via Cloudflare',
                        'timezone': 'Asia/Kolkata', 'records': rows})
                report['indices'][sym] = summary
                if primary:
                    expected = summary.get('expectedMinutes')
                    front = summary.get('frontAvailable')
                    full = summary.get('completeSnapshotMinutes')
                    if not (type(expected) is int and expected > 0 and type(front) is int
                            and type(full) is int and full == front == expected):
                        market_gaps.append(f'{day} {sym} incomplete evidence. Front IV {front}/{expected}, '
                                           f'complete {full}/{expected}. Keep gaps excluded.')
                write_summary('|'+sym+'|'+ '|'.join(str(summary.get(k, 'unknown')) for k in (
                    'expectedMinutes', 'googleMissingChains', 'recoveredChains', 'ivOnlyRecords', 'recoveredFrontPairs', 'frontAvailable',
                    'recoveredQuoteGroups', 'recoveredReferences', 'completeSnapshotMinutes'))+'|')
                if primary and summary.get('googleFallbackChains'):
                    fallback.append(f"{day} {sym} used {summary['googleFallbackChains']} Google fallback chains.")
                if summary.get('catalogueOmissions'):
                    findings.append(f"{day} {sym} omitted listed expiries " + ", ".join(summary['catalogueOmissions']))
                if summary.get("unconfirmedExpiries"):
                    findings.append(f"{day} {sym} expiries without dated Google evidence " +
                                    ", ".join(summary["unconfirmedExpiries"]))
                if summary.get("pendingListingChanges"):
                    findings.append(f"{day} {sym} previously listed unexpired dates need review " +
                                    ", ".join(summary["pendingListingChanges"]))
                if summary.get("priorCatalogueUnavailable"):
                    findings.append(f"{day} {sym} has no verified previous listing in the last seven days.")
                if summary.get('quoteReadError') or summary.get('rejectedQuoteGroups'):
                    findings.append(f'{day} {sym} quote verification incomplete. Check the private recovery report.')
                for k in ('missingFrontIV', 'incompleteChains', 'missingBackupChains', 'missingBackupIVReceipts',
                          'missingReferenceMinutes', 'missingOptionBookMinutes', 'missingBackupQuotes'):
                    if summary.get(k):
                        target = market_gaps if primary and k == 'missingFrontIV' else findings
                        target.append(f'{day} {sym} {k} '+', '.join(summary[k][:12]) + (' …' if len(summary[k]) > 12 else ''))
                if summary['rejectedBackupRecords']:
                    findings.append(f'{day} {sym} invalid Cloudflare data withheld.')
            except Exception as err:
                findings.append(f'{day} {sym} verification or Drive readback failed ({type(err).__name__}).')
    # Missing sources must never be interpreted as healthy. The operator
    # still receives the verified packs for any working indices.
    if primary and isinstance(archive, Archive):
        findings.extend(capacity(report, root, archive.mirror.service, db, archive))
    for name, size in sorted(db.sizes.items()):
        if size >= 350_000_000:
            findings.append(f'{name} storage at {size / 1e6:.1f} MB of 500 MB.')
    if sum(db.sizes.values()) >= 3_500_000_000:
        findings.append('Cloudflare D1 storage at or above 70% of 5 GB.')
    if primary and set(marks) == set(KEYS):
        report['primaryMarks'] = marks
        report['source'] = 'cloudflare'
        for line in fallback:
            write_summary("- "+line)
    else:
        findings.extend(fallback)
    if market_gaps and not findings and primary and isinstance(archive, Archive):
        try:
            if review_gap(report, archive, windows):
                market_gaps.clear()
        except Exception as err:
            findings.append(f'{day} prior gap comparison failed ({type(err).__name__}).')
    findings.extend(market_gaps)
    report['findings'] = findings
    archive.store(day+'-report', report)
    if primary and isinstance(archive, Archive) and os.getenv("GITHUB_OUTPUT"):
        if mark := recovery_evidence.evidence(report):
            with open(os.environ["GITHUB_OUTPUT"], "a", encoding="utf8") as out:
                print("verified="+mark, file=out)
    for msg in findings:
        write_summary('- '+msg)
    if len(report['indices']) != len(KEYS):
        raise RuntimeError('Not all five indices verified. See summary.')
    # Only the notification can be retired. The report stored and read back
    # above, the actual gaps and the separate complete-recovery test stand.
    if primary and isinstance(archive, Archive) and recovery_evidence.accepted_incident(report):
        write_summary("Previously accepted findings match the sealed archives. Kept in the dated report.")
        return []
    if report.get("repeatedFrontGaps") and os.getenv("GITHUB_ENV"):
        with open(os.environ["GITHUB_ENV"], "a", encoding="utf-8") as stream:
            print("RECHECKED_GAP_DAY="+day, file=stream)
    return findings


def session_directory(day, now, through, windows, checkpoint):
    """Do not mint a new verified daily receipt from an unverified first write."""
    if not windows or (not through and minute(now-timedelta(minutes=1)) <=
                       minute(max(periods[-1][1] for periods in windows.values()))):
        return None
    if day == now.date().isoformat() and not through:
        try:
            return contract_reference.directory(day)
        except (OSError, ValueError, KeyError, TypeError, OverflowError, EOFError, zlib.error):
            write_summary("::warning::Public option listing unavailable. Checking the same session's cache.")
    reference = contract_reference.cached_directory(checkpoint, day)
    # Prior archives predate directory retention. Never reassign today's IDs to them.
    if not reference and day >= contract_reference.DIRECTORY_START:
        raise ValueError("No dated option directory. Holding the recovery write and preserving original captures.")
    return reference


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--day', type=date.fromisoformat)
    parser.add_argument('--through', help='Optional inclusive IST minute for an intraday run')
    parser.add_argument('--report', required=True, type=Path)
    args = parser.parse_args()
    now = datetime.now(IST)
    day = args.day or (now.date()-timedelta(days=int(now.hour < 8)))
    check(START <= day.isoformat() <= now.date().isoformat())
    windows = exchange_windows(day.isoformat())
    reference = session_directory(day.isoformat(), now, args.through, windows, os.getenv("VL_CONTRACT_REFERENCE"))
    token = contract_reference.current.set(reference)
    try:
        with TemporaryDirectory() as tmp:
            result = run(str(day), now, Path(tmp), through=args.through, windows=windows)
    finally:
        contract_reference.current.reset(token)
    if result is not None:
        args.report.write_bytes(encode(result))
        if os.getenv('GITHUB_ENV'):
            with open(os.environ['GITHUB_ENV'], 'a', encoding='utf-8') as stream:
                print('RECOVERY_DAY='+day.isoformat(), file=stream)


if __name__ == '__main__':
    main()
