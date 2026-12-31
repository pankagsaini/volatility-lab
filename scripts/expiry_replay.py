"""Last completed expiry per index. Project already verified books, never fetch quotes."""
from datetime import datetime
import gzip
import json
from math import isfinite
import os
from pathlib import Path
import re

from scripts import snapshot_books as books
from scripts.contract_reference import SYMBOLS, IST
from scripts.refresh_pricing_inputs import rate_check_time

SYMS = frozenset(SYMBOLS.values())
MIN = 60000
LIMIT = 6_000_000
NAME = "expiry-replay.json"
FIELDS = {"day", "symbol", "lot", "future", "start", "end", "grid", "rows", "rates"}


def check(ok):
    if not ok:
        raise ValueError("Invalid expiry buyer observations")


def number(v):
    return type(v) in (float, int) and isfinite(v) and abs(v) < 1e13


def instrument(sym, key):
    return isinstance(key, str) and re.fullmatch(("BSE" if sym == "SENSEX" else "NSE") + r"_FO\|[0-9]{1,12}", key)


def validate(packet, sym, day):
    """Strict allowlist on both sides of the private to public boundary."""
    check(sym in SYMS and set(packet) == FIELDS and packet["symbol"] == sym and packet["day"] == day)
    start, end, lot, future, grid = (packet[k] for k in ("start", "end", "lot", "future", "grid"))
    check(type(start) is int and type(end) is int and start % MIN == end % MIN == 0 and 0 < end-start <= 720*MIN)
    check(all(datetime.fromtimestamp(t/1000, IST).date().isoformat() == day for t in (start, end)))
    check(type(lot) is int and 0 < lot <= 10000)
    check(instrument(sym, future) or (future is None and sym in ("NIFTY", "SENSEX")))
    check(isinstance(grid, list) and 3 <= len(grid) <= 2000 and all(number(k) and k > 0 for k in grid)
          and grid == sorted(set(grid)))
    check(isinstance(packet["rates"], list) and len(packet["rates"]) <= 1000)
    for stamp, rate in packet["rates"]:
        check(type(stamp) is int and start-7*86400000 <= stamp < end and number(rate) and 0 < rate < .3)
    seen, keys, prior = {}, {}, start-1
    check(isinstance(packet["rows"], list) and 0 < len(packet["rows"]) <= 720)
    for row in packet["rows"]:
        t, at, ready, spot, cash, cash_at, atm, ce, pe, quote, legs = row
        check(all(type(v) is int for v in (t, at, ready, cash_at)))
        check(start <= t < end and prior < t and t % MIN == 0 and t <= at <= ready < t+MIN and 0 <= ready-cash_at <= MIN)
        prior = t
        check(number(spot) and number(cash) and min(spot, cash) > 0 and number(atm) and
              min(grid, key=lambda k: (abs(k-spot), k)) == atm)
        check(all(v is None or number(v) and v > 0 for v in (ce, pe)))
        check(quote is None or (future and len(quote) == 5 and all(number(v) for v in quote)
              and 0 <= ready-quote[-1] <= MIN))
        check(isinstance(legs, list) and len(legs) <= 100)
        used = set()
        for leg in legs:
            k, side, key, iv, delta, gamma, theta, vega, flag, bid, ask, bq, aq, clock = leg
            check(instrument(sym, key) and key != future and number(k) and k in grid and
                  type(side) is int and side in (1, -1) and key not in used)
            used.add(key)
            check(seen.setdefault(key, (k, side)) == (k, side) and keys.setdefault((k, side), key) == key)
            check(all(v is None or number(v) for v in leg[3:]) and flag in (0, 1))
            check((iv is None or iv > 0) and (delta is None or abs(delta) <= 1))
            check((clock is None and all(v is None for v in leg[9:])) or
                  (type(clock) is int and 0 <= ready-clock <= MIN and all(number(v) for v in leg[9:])))
    return packet


def leg_values(leg):
    md, g = leg["market_data"], leg["option_greeks"]
    iv = g.get("iv")
    values = [iv if number(iv) and iv > 0 else None, *(g.get(k) for k in ("delta", "gamma", "theta", "vega"))]
    book = [None]*5
    if md.get("quote_source") == books.SOURCE and all(number(md.get(k)) for k in (
            "bid_price", "ask_price", "bid_qty", "ask_qty")):
        book = [md[k] for k in ("bid_price", "ask_price", "bid_qty", "ask_qty")] + [books.millis(md["quote_timestamp"])]
    ltp = md.get("ltp")
    good = book[-1] and number(ltp) and md.get("volume") != 0 and 0 < book[0] <= ltp <= book[1]
    return [*values, int(not good), *book]


def frame(doc, t, sym, day, grid, future, held):
    rec, = (r for r in doc["records"] if r["label"] == sym+"|"+day)
    ref, = (r for r in doc["records"] if r["label"] == "quotes")
    at = books.millis(rec["chain_retrieved_at"])
    ready = max(books.millis(r["retrieved_at"]) for r in (rec, ref))
    quotes = {q["instrument_token"]: q for q in ref["data"].values()}
    cash = quotes[next(k for k, s in SYMBOLS.items() if s == sym)]
    spot = rec["data"][0]["underlying_spot_price"]
    check(all(n["underlying_spot_price"] == spot and n["expiry"] == day for n in rec["data"]))
    nodes = {n["strike_price"]: n for n in rec["data"]}
    check(len(nodes) == len(rec["data"]))
    atm = min(grid, key=lambda k: (abs(k-spot), k))
    mid = cash["last_price"]
    future_book = None
    if future and books.two_sided(quotes[future]):
        q = quotes[future]
        bid, ask = q["depth"]["buy"][0], q["depth"]["sell"][0]
        future_book = [bid["price"], ask["price"], bid["quantity"], ask["quantity"], books.millis(q["timestamp"])]
    # Keep only the selected sides, their next ITM comparisons, previously
    # selectable contracts for exit bids and the seven weekly parity pairs.
    nearby = set() if future else set(sorted(nodes, key=lambda k: (abs(k-mid), k))[:7])
    legs, atm_iv = [], []
    for side, field in [(1, "call_options"), (-1, "put_options")]:
        available = {k: n[field] for k, n in nodes.items() if n.get(field)}
        atm_iv.append(leg_values(available[atm])[0] if atm in available else None)
        choices = []
        for k, leg in available.items():
            g = leg["option_greeks"]
            delta, iv = g.get("delta"), g.get("iv")
            if (number(delta) and .5 <= side*delta <= .6 and number(iv) and iv > 0
                    and side*(spot-k) >= 0 and side*(mid-k) >= 0 and k in grid):
                choices.append((abs(delta), abs(spot-k), k))
        keep = nearby | {atm}
        if choices:
            best = min(choices)[2]
            held.add((side, best))
            j = grid.index(best)-side
            if 0 <= j < len(grid):
                keep.add(grid[j])
        for k in sorted(keep | {k for s, k in held if s == side}):
            leg = available.get(k)
            if leg and k in grid:
                values = leg_values(leg)
                if values[-1] or k in keep or any(x[2] == k for x in choices):
                    legs.append([k, side, leg["instrument_key"], *values])
    return [t, at, ready, spot, mid, books.millis(cash["timestamp"]), atm, *atm_iv, future_book, legs]


def build(files, sym, day, start, end, lot, future, grid):
    rows, held = [], set()
    for f in files:
        path = Path(f)
        t = int(path.stem.split(".")[0])
        if start <= t < end:
            try:
                doc = json.loads(gzip.decompress(path.read_bytes()))
                rows.append(frame(doc, t, sym, day, grid, future, held))
            except (KeyError, TypeError, ValueError, IndexError, OSError, StopIteration):
                continue
    return validate(dict(symbol=sym, day=day, start=start, end=end, lot=lot, future=future,
                         grid=grid, rows=rows, rates=[]), sym, day)


def retain(folder, report, inventory, load):
    """Read only linked, sealed desk packs. Keep one validated expiry per index."""
    day = report["day"]
    for sym, info in report["indices"].items():
        if day not in info.get("atmByExpiry", {}) or day < "2026-12-31":
            continue
        dest = folder / (sym+".replay")
        if dest.is_file() and json.loads(dest.read_bytes())["day"] > day:
            continue
        doc = load(inventory[info["primaryPack"]], day+"-"+sym+"-desk")
        check(doc["symbol"] == sym and doc["day"] == day and doc["schema"] == 1
              and doc["archive"] == info["verifiedArchive"])
        if "buyer" in doc:
            packet = validate(doc["buyer"], sym, day)
            temp = dest.with_suffix(".tmp")
            temp.write_text(json.dumps(packet, allow_nan=False, separators=(",", ":")), encoding="ascii")
            temp.replace(dest)


def attach_rates(packet, observations):
    # A later rate must never leak into an earlier quote.
    rates = {}
    for r in observations:
        stamp = int(rate_check_time(r).timestamp()*1000)
        if packet["start"]-7*86400000 <= stamp < packet["end"]:
            rates[stamp] = r["model_rate"]
    # Carry only the last known observation at open and changes during the session.
    before = max((t for t in rates if t <= packet["start"]), default=None)
    packet["rates"] = [[t, v] for t, v in sorted(rates.items()) if t == before or t > packet["start"]]
    return packet


def publish(docs, folder, previous, now):
    path = docs / NAME
    result = json.loads(path.read_bytes())
    check(set(result) == SYMS)
    observations = json.loads((docs/"eod-chains.json").read_bytes())["rate_observations"]
    for sym in sorted(SYMS):
        prior = result[sym]
        validate(prior, sym, prior["day"])
        try:
            old = previous.get(sym)
            if old and old["day"] > prior["day"] and old["end"] <= now:
                prior = validate(old, sym, old["day"])
        except (KeyError, TypeError, ValueError, AttributeError, OverflowError, OSError):
            print("::warning::Rejected prior replay", sym)
        cached = folder / (sym+".replay")
        try:
            if cached.is_file():
                packet = json.loads(cached.read_bytes())
                if packet["day"] >= prior["day"] and packet["end"] <= now:
                    validate(packet, sym, packet["day"])
                    current = attach_rates(packet, observations)
                    if current["day"] == prior["day"]:
                        # Preserve the original rate history when the EOD
                        # rate window no longer covers an older monthly expiry.
                        current["rates"] = sorted({t: r for t, r in current["rates"]+prior["rates"]}.items())
                    if current["day"] > prior["day"] or len(current["rows"]) >= len(prior["rows"]):
                        prior = validate(current, sym, current["day"])
        except (KeyError, TypeError, ValueError, AttributeError, OverflowError, OSError):
            print("::warning::Retaining dated replay", sym)
        result[sym] = prior
        print(sym, "recorded expiry", prior["day"], len(prior["rows"]))
    raw = json.dumps(result, allow_nan=False, separators=(",", ":")).encode("ascii")
    check(len(raw) <= LIMIT)
    temp = path.with_suffix(".tmp")
    temp.write_bytes(raw)
    temp.replace(path)


if __name__ == "__main__":
    from scripts.public_artifact import fetch_json
    try:
        previous = fetch_json(NAME, LIMIT)
    except Exception:
        previous = {}
    publish(Path("docs"), Path(os.environ["VL_PRIMARY_CACHE"]), previous, datetime.now(IST).timestamp()*1000)
