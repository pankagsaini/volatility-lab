"""Read-only comparison evidence for the bounded overnight D1 cleanup.

The manifest authenticates the stored block receipts. The separate evidence hash
also binds the D1 clocks and catalogue across observations. No Drive download or
claim about the current availability of the original objects is made here.
"""
from datetime import date, datetime, timedelta, timezone
from hashlib import sha256
import json
import re

IST = timezone(timedelta(hours=5, minutes=30))
MINUTE = 60_000
DAY = 1440 * MINUTE
HEX = re.compile("[0-9a-f]{64}")
REVIEW_DATE = "2026-12-21"


def content_review(day):
    return day in (REVIEW_DATE, "2026-12-24")


def _protected_columns(label, disposable, cutoff):
    """Only project protected payloads in the existing, indexed day query."""
    _check(label in ("expiry", "label") and type(cutoff) is int)
    _check(len(disposable) <= 480 and all(type(t) is int for t in disposable))
    # These are validated minute integers from the sealed timetable. No SQL
    # parameters per minute, additional scans or per-row calls to D1.
    ticks = ",".join(map(str, sorted(disposable))) or "-1"
    extra = ",expected,received,fresh,usable" if label == "label" else ""
    return (f",requested_ms,received_ms{extra},CASE WHEN minute IN ({ticks}) "
            f"AND ({label}<>? OR minute<{cutoff}) THEN NULL ELSE hex(payload) END AS protected_body")


def _check(condition):
    if not condition:
        raise ValueError("Invalid retention evidence")


def _encode(value, *, ordered=False):
    return json.dumps(value, separators=(",", ":"), ensure_ascii=False, allow_nan=False,
                      sort_keys=not ordered).encode()


def _hash(value):
    return sha256(_encode(value)).hexdigest()


def _unique(pairs):
    obj = dict(pairs)
    _check(len(obj) == len(pairs))
    return obj


def _documents(rows):
    return _unique([(r["id"], json.loads(r["data"], object_pairs_hook=_unique)) for r in rows])


def _schedule(hours, symbol, start):
    windows = hours["BFO" if symbol == "SENSEX" else "NFO"]
    slots = []
    previous = start - 1
    for a, b in windows:
        _check(type(a) is type(b) is int and previous < a < b < start + DAY and a % MINUTE == b % MINUTE == 0)
        slots.extend(range(a, b, MINUTE))
        previous = b
    _check(0 < len(slots) < 480)
    slots.append(previous)
    cutoff = min(previous, start + 930 * MINUTE) if slots[0] == start + 555 * MINUTE else previous
    return slots, cutoff


def key_proof(times, cutoff, dates, stats):
    """Match archive.mjs. The manifest seals this and the corresponding VL1 hash."""
    def clock(t):
        return datetime.fromtimestamp(t // 1000, IST).strftime("%H%M")
    mask = int(stats["chains"] == len(times)) + 2 * int(stats["books"] == len(times))
    return "/".join((",".join(map(clock, times)), clock(cutoff), ",".join(dates), str(mask)))


def _verified(files, state, prefix, day, symbol, slots):
    _check(state["done"] is True and type(state["next"]) is type(state["expected"]) is int
           and state["next"] == state["expected"] == len(slots) and 0 < len(files) <= 240)
    manifest = dict(day=day, symbol=symbol, source="Upstox via Cloudflare", slots=slots, files=list(files.values()))
    # Workers serialize the insertion order of the header and each parsed receipt.
    raw = _encode(manifest, ordered=True)
    receipt = state["receipt"]
    digest = sha256(raw).hexdigest()
    _check(receipt["hash"] == digest and type(receipt["size"]) is int and receipt["size"] == len(raw)
           and receipt["name"] == f"{day}-{symbol}-manifest-{digest}.json")
    allowed = {"chains": set(), "books": set()}
    front = set()
    pos = 0
    for path, file in files.items():
        stats = file["stats"]
        n = stats["expected"]
        _check(type(n) is int and 1 <= n <= 4 and pos + n <= len(slots))
        times = slots[pos:pos+n]
        clocks = [datetime.fromtimestamp(t // 1000, IST).strftime("%H%M") for t in times]
        _check(path == prefix + "/" + clocks[0] and HEX.fullmatch(file["hash"])
               and type(file["size"]) is int and file["size"] > 0
               and file["name"] == f"{day}-{symbol}-{clocks[0]}-{file['hash']}.vl1")
        missing = stats["missing"]
        _check(isinstance(missing, list) and len(missing) <= n)
        for clock, iv, chains, books in missing:
            _check(clock in clocks and type(iv) is type(chains) is type(books) is bool and (iv or chains or books))
        _check(len({m[0] for m in missing}) == len(missing))
        gaps = {m[0] for m in missing if m[1]}
        front.update(t for t, clock in zip(times, clocks, strict=True) if clock not in gaps)
        for field, index in (("front", 1), ("chains", 2), ("books", 3)):
            _check(type(stats[field]) is int and stats[field] == n - sum(m[index] for m in missing))
            if field in allowed and stats[field] == n:
                allowed[field].update(times)
        _check(type(stats["full"]) is int and stats["full"] == n - len(missing))
        pos += n
    _check(pos == len(slots))
    return digest, allowed, front


def _snapshot(read, symbol, day, before=False):
    _check(symbol in ("NIFTY", "SENSEX", "BANKNIFTY", "FINNIFTY", "MIDCPNIFTY") and date.fromisoformat(day).isoformat() == day and day >= "2026-12-17")
    start = int(datetime.fromisoformat(day).replace(tzinfo=IST).timestamp()) * 1000
    bounds = (start, start + DAY)
    tmp = "EOD_" + symbol
    hours_key, listed, prefix = "hours/" + day, "listed/" + day, "d1-export/v1/" + day
    lookup = "SELECT id,data FROM daily WHERE id IN (?,?)"
    clocks = _documents(read("NIFTY", lookup, (hours_key, "partial-hours/" + day)))
    metadata = _documents(read(symbol, lookup, (listed, prefix)))
    files = _documents(read(symbol, "SELECT id,data FROM daily WHERE id>=? AND id<? ORDER BY id LIMIT 241",
                            (prefix + "/", prefix + "0")))
    if not clocks and not metadata and not files:
        # Any trace of an incomplete date invalidates a no-session observation.
        for binding, table in ((symbol, "iv"), (tmp, "chains"), (tmp, "books"), (symbol, "incidents")):
            _check(not read(binding, f"SELECT minute FROM {table} WHERE minute>=? AND minute<? LIMIT 1", bounds))
        _check(not read(symbol, "SELECT id FROM daily WHERE id=?", ("lease/" + prefix,)))
        return {"status": "no_session"}

    hours, dates = clocks[hours_key], metadata[listed]
    slots, cutoff = _schedule(hours, symbol, start)
    _check(isinstance(dates, list) and 1 <= len(dates) <= (9 if symbol in ("NIFTY", "SENSEX") else 3) and dates == sorted(set(dates))
           and all(date.fromisoformat(d).isoformat() == d and d >= day for d in dates))
    _check(dates[-1] > day)
    digest, allowed, front = _verified(files, metadata[prefix], prefix, day, symbol, slots)
    minutes = set(slots)

    def keys(rows, label):
        result = []
        for row in rows:
            t, key = row["minute"], row[label]
            _check(row["symbol"] == symbol and type(t) is int and t in minutes
                   and (key in dates or (label == "label" and key == "reference")))
            result.append((t, key))
        _check(result == sorted(set(result)))
        return result

    # Bound response sizes even for a full session of 41-strike IV rows.
    iv = []
    for first in range(*bounds, 240 * MINUTE):
        iv.extend(read(symbol, "SELECT * FROM iv WHERE minute>=? AND minute<? ORDER BY minute,expiry LIMIT 2161",
                       (first, first + 240 * MINUTE)))
    iv_keys = keys(iv, "expiry")
    _check(iv and all(k != day or t < cutoff for t, k in iv_keys))
    # A complete front in a sealed block requires a surviving paired front row.
    paired = {k for k, r in zip(iv_keys, iv, strict=True)
              if all(r[side] is not None and r[side] > 0 for side in ("call_iv", "put_iv"))}
    next_front = next(d for d in dates if d > day)
    _check(all((t, dates[0] if t < cutoff else next_front) in paired for t in front))
    proof = dict(status="sealed", ivRows=len(iv), ivHash=_hash(iv),
                 evidenceHash=_hash([digest, hours, dates]))
    for table, label in (("chains", "expiry"), ("books", "label")):
        verify_bytes = content_review(day)
        columns = _protected_columns(label, allowed[table], cutoff) if verify_bytes else ""
        rows = read(tmp, f"SELECT minute,{label},symbol{columns} FROM {table} WHERE minute>=? AND minute<? "
                         f"ORDER BY minute,{label} LIMIT 4801", (day, *bounds) if verify_bytes else bounds)
        inventory = keys(rows, label)
        if before:
            # A sealed complete group implies every active key must still exist
            # before cleanup. Never infer a deletion from a smaller baseline.
            present = set(inventory)
            for t in allowed[table]:
                required = [d for d in dates if d > day or t < cutoff]
                if table == "books":
                    required.append("reference")
                _check(all((t, k) in present for k in required))
        protected = [(t, k) for t, k in inventory
                     if t not in allowed[table] or (k == day and t >= cutoff)]
        contents = protected
        if verify_bytes:
            keep = set(protected)
            contents = [r for key, r in zip(inventory, rows, strict=True) if key in keep]
            for row in contents:
                body = row["protected_body"]
                _check(isinstance(body, str) and len(body) % 2 == 0 and re.fullmatch("[0-9A-F]+", body))
        proof[table] = dict(eligible=len(rows)-len(protected), protected=len(protected), protectedHash=_hash(contents))
    return proof


def snapshot(read, symbol: str, day: str, *, before=False) -> dict:
    """Summarize one IST target day with indexed reads only. No raw keys leave this function."""
    try:
        return _snapshot(read, symbol, day, before)
    except (ValueError, KeyError, TypeError, AttributeError, IndexError, OverflowError, OSError):
        raise ValueError("Incomplete or inconsistent D1 retention evidence") from None
