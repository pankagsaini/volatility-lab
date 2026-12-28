"""Import one collector's completed session into a sparse replay overlay."""

import argparse
import gzip
import hashlib
import json
import math
import os
import re
import shutil
import sys
import tempfile
from datetime import date, datetime, time, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from scripts.build_replay_data import build, event_millis, source_limit, unique_quotes  # noqa: E402
from scripts.rebuild_backtest_archive import PRIMARY, SECONDARY, SPOT_TOKENS, published_closes  # noqa: E402
from volatility_lab.core.market_calendar import (  # noqa: E402
    CalendarHorizonError, IST, SPLIT_SESSIONS, expiry_close, last_trading_day_on_or_before, session_window,
)
from volatility_lab.core.option_book import book_issue  # noqa: E402

GROUPS = {"primary": PRIMARY, "secondary": SECONDARY}
SNAPSHOT = re.compile(r"(\d{4}-\d\d-\d\d)_snapshot_(\d{6})_(complete|partial)\.json\.gz")
CANDLE = "Upstox 1-minute candle close"


def read(path):
    return json.loads(path.read_bytes())


def encode(value):
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"), allow_nan=False).encode()


def digest(raw):
    return hashlib.sha256(raw).hexdigest()


def stamp(value):
    parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if parsed.utcoffset() is None:
        raise ValueError("Capture timestamp lacks a timezone")
    return parsed.astimezone(IST)


def timestamped_book(leg, reference, *, start_ms=0, receipt_ms=None, full_quotes=None):
    md = leg.get("market_data") or {}
    observed = int(reference.timestamp()*1000)
    limit = source_limit(leg, full_quotes or {}, observed if receipt_ms is None else receipt_ms, observed)
    quoted = event_millis(md.get("quote_timestamp"))
    return (md.get("quote_source") == "Upstox /v2/market-quote/quotes" and quoted is not None
            and max(start_ms, observed - 120000) <= quoted <= limit
            and not book_issue(md.get("bid_price"), md.get("ask_price"), md.get("bid_qty"), md.get("ask_qty")))


def minute_ranges(minutes):
    ranges = []
    for minute in sorted(minutes):
        if ranges and ranges[-1][-1] + timedelta(minutes=1) == minute:
            ranges[-1][-1] = minute
        else:
            ranges.append([minute, minute])
    return [start.strftime("%H:%M") + ("–" + end.strftime("%H:%M") if start != end else "") for start, end in ranges]


def trading_periods(window):
    """Normalize both a single dated pair and broker rows for a split session."""
    if not isinstance(window, (list, tuple)) or not window:
        raise ValueError("Missing or undated exchange session window")
    rows = [window] if isinstance(window[0], datetime) else window
    periods = []
    for pair in rows:
        if (not isinstance(pair, (tuple, list)) or len(pair) != 2
                or any(not isinstance(t, datetime) or t.utcoffset() is None for t in pair)):
            raise ValueError("Missing or undated exchange session window")
        start, end = (t.astimezone(IST) for t in pair)
        if end <= start or start.date() != end.date():
            raise ValueError("Invalid derivative session timing")
        periods.append((start, end))
    periods = sorted(set(periods))
    if any(end > following for (_, end), (following, _) in zip(periods, periods[1:])):
        raise ValueError("Overlapping derivative session timings")
    return tuple(periods)


def minute_coverage(window, native, books, candle_points, *, cutoff=None):
    expected = set()
    for period in trading_periods(window):
        start, end = [t.replace(second=0, microsecond=0) for t in period]
        expected.update(start + timedelta(minutes=i) for i in range(int((end-start).total_seconds()//60)+1))
    if cutoff is not None:
        expected = {minute for minute in expected if minute < cutoff}
        if not expected:
            raise ValueError("No verified trading period before expiry")
    end = max(expected)
    candles = {stamp(p["at"]).replace(second=0, microsecond=0) for p in candle_points if p["source"] == CANDLE}
    native = expected & native
    books = native & books
    return {"expectedMinutes": len(expected), "nativeMinutes": len(native), "bookMinutes": len(books),
            "candleOnlyMinutes": len((candles & expected)-native), "nativeClose": end in native, "bookAtClose": end in books,
            "unresolvedMinutes": len(expected - native - candles),
            "unresolvedRanges": minute_ranges(expected - native - candles),
            "missingNativeRanges": minute_ranges(expected-native), "missingBookRanges": minute_ranges(expected-books)}


def archived_periods(bounds, day, *, primary):
    """Interpret the collector's dated windows independently of the importer calendar."""
    if primary:
        if bounds["day"] != day:
            raise ValueError("Mismatched archived exchange date")
        midnight = datetime.combine(date.fromisoformat(day), time(), IST)
        pairs = [tuple(midnight + timedelta(minutes=row[key]) for key in ("startMins", "endMins"))
                 for row in bounds.get("windows", [bounds])]
    else:
        pairs = [tuple(datetime.fromtimestamp(row[key] / 1000, IST) for key in ("start", "end"))
                 for row in bounds.get("windows", [bounds])]
    periods = trading_periods(pairs)
    if any(start.date().isoformat() != day for start, _ in periods):
        raise ValueError("Mismatched archived exchange date")
    return periods


def paired_coverage(contract):
    """Measure two-leg evidence at the captured ATM. This is not a fixed-strike fill check."""
    points = trades = books = entries = 0
    lot = contract.get("lot")
    for p in contract["points"]:
        if p["source"] == CANDLE:
            continue
        points += 1
        atm = p.get("atm")
        if not atm:
            continue
        events = p.get("quoteEvidence", {}).get(f"{atm:g}")
        if not events or len(events) != 2 or not all(events):
            continue
        observed = stamp(p["at"])
        ms = int(observed.timestamp()*1000)
        chain = next((row for row in p.get("chain", []) if row[0] == atm), None)
        if chain and all((chain[i] or 0) > 0 for i in (1, 6)) and all(
                type(ev[0]) is int and 0 <= ms - ev[0] <= 120000
                and (len(ev) == 1 or (len(ev) == 6 and type(ev[1]) is int and ev[0] <= ev[1] <= ms))
                for ev in events):
            trades += 1
            if (observed.hour, observed.minute) == (9, 22):
                entries += 1
        if (lot and lot > 0 and all(len(ev) == 6 and type(ev[1]) is int
                and 0 <= ms - ev[1] <= 120000 and not book_issue(*ev[2:])
                and min(ev[4:]) >= lot for ev in events)
                and abs(events[0][1] - events[1][1]) <= 30000):
            books += 1
    return dict(nativePoints=points, atmTradePairs=trades, atmBookPairs=books, atmTradePairsAt0922=entries)


def expiry_coverage(contract, window):
    """Count recorded minutes for this expiry alone; a book can belong to any of its strikes."""
    cutoff = expiry_close(contract["date"]) if contract.get("date") and contract.get("expiry") == contract["date"] else None
    points = [p for p in contract["points"] if not cutoff or stamp(p["at"]) < cutoff]
    native, books = set(), set()
    for point in points:
        if point["source"] == CANDLE:
            continue
        at = stamp(point["at"])
        minute = at.replace(second=0, microsecond=0)
        native.add(minute)
        now_ms = int(at.timestamp() * 1000)
        if any(event and len(event) == 6 and 0 <= now_ms - event[1] <= 120000
               for sides in point.get("quoteEvidence", {}).values() for event in sides):
            books.add(minute)
    return {**minute_coverage(window, native, books, points, cutoff=cutoff),
            **paired_coverage(dict(contract, points=points))}


def front_pair_counts(day, listed, by_expiry):
    """Bind health counts to the session's first listed expiry, independent of replay selection."""
    fields = ("nativePoints", "atmTradePairs", "atmBookPairs", "atmTradePairsAt0922")
    eligible = [exp for exp in listed if date.fromisoformat(exp).isoformat() == exp and exp >= day]
    result = dict.fromkeys(fields, 0)
    if eligible:
        front = min(eligible)
        result["pairedExpiry"] = front
        # An absent front must flag missing coverage even if a later expiry
        # has healthy quotes. Keep each expiry's own evidence unchanged.
        if front in by_expiry:
            result.update({k: by_expiry[front][k] for k in fields})
    return result


def grid_digest(contracts, listed):
    """Fingerprint the paired strike grid, including both broker instrument keys."""
    sides = {}
    keys = set()
    for expiry, strike, kind, key in contracts:
        cell = sides.setdefault((expiry, float(strike)), {})
        if kind in cell or key in keys:
            return None
        cell[kind] = key
        keys.add(key)
    if (not sides or any(set(cell) != {"CE", "PE"} for cell in sides.values())
            or {d for d, _ in sides} != set(listed)):
        return None
    return digest(encode([[d, k, cell["CE"], cell["PE"]] for (d, k), cell in sorted(sides.items())]))


def recovery_proof(inventory, periods):
    """Reuse the whole import, independently of the two neighbours used for recovery."""
    first, end = periods[0][0], periods[-1][1]
    if len(periods) == 1 and first.time() == time(9, 15):
        end = min(end, first.replace(hour=15, minute=30))
    complete = inventory.get("strikes", set()) <= {(e, k) for e, k, _, _ in inventory["contracts"]}
    return {"grid": grid_digest(inventory["contracts"], inventory["listed"]) if complete else None,
            "periods": [[s.isoformat(), min(e, end).isoformat()] for s, e in periods]}


def inspect_capture(path, day, group, market_windows, now, observations=None, inventory=None):
    match = SNAPSHOT.fullmatch(path.name)
    if not match or match[1] != day:
        raise ValueError("Unexpected capture filename")
    with gzip.open(path, "rt", encoding="utf-8") as stream:
        doc = json.load(stream)
    at = stamp(doc["retrieved_at"])
    if (
        doc.get("schema") != 1
        or doc.get("provider") != "Upstox"
        or doc.get("mode") != "snapshot"
        or doc.get("status") != match[3]
        or doc.get("day") != day
        or at.date().isoformat() != day
    ):
        raise ValueError("Capture envelope or date is inconsistent")
    if group == "secondary":
        if doc.get("feed") != "index-pilot" or doc["exchange_session"]["day"] != day:
            raise ValueError("Missing secondary feed identity")
        windows = {exchange: archived_periods(bounds, day, primary=False)
                   for exchange, bounds in doc["exchange_session"]["exchanges"].items()
                   if exchange in ("NFO", "BFO")}
    else:
        if doc.get("feed") or doc.get("nfo_session_validated") is not True:
            raise ValueError("Missing primary exchange validation")
        windows = {"NFO": archived_periods(doc["nfo_window"], day, primary=True)} if doc.get("nfo_window") else {}
    labels = set()
    full_quotes = unique_quotes(doc.get("records", []) + doc.get("option_only", {}).get("records", []))
    for book in [doc, doc.get("option_only", {})]:
        indices = book.get("catalogue", {}).get("indices", {}) if book is doc else book.get("indices", {})
        if set(indices).difference(GROUPS[group]):
            raise ValueError("Unexpected index in capture catalogue")
        if inventory is not None:
            for symbol, listing in indices.items():
                if symbol in inventory:
                    inventory[symbol]["listed"].update(listing["option_expiries"])
        for rec in book.get("records", []):
            label = rec["label"]
            if label == "quotes":
                continue
            sym, expiry = label.split("|")
            if (
                label in labels
                or sym not in indices
                or expiry not in indices[sym]["option_expiries"]
                or date.fromisoformat(expiry).isoformat() != expiry
                or expiry < day
            ):
                raise ValueError("Unexpected chain label, expiry or symbol")
            labels.add(label)
            if sym not in market_windows:
                raise ValueError("Chain for an index whose exchange is closed")
            periods = market_windows[sym]
            if group == "secondary" or windows:
                archived = windows["BFO" if sym == "SENSEX" else "NFO"]
                if not any(start <= at < end + timedelta(minutes=1) for start, end in archived):
                    raise ValueError("Capture outside its archived exchange session")
            active = next(((start, end) for start, end in periods
                           if start <= at < end + timedelta(minutes=1)), None)
            if not active or now < active[1] + timedelta(minutes=1):
                raise ValueError("Capture outside confirmed exchange session")
            # A primary chain without book enrichment has only its original retrieval time.
            captured = stamp(rec.get("chain_retrieved_at") or rec["retrieved_at"])
            receipt = stamp(rec["retrieved_at"])
            if not active[0] <= captured <= receipt <= at or at - captured > timedelta(minutes=1):
                raise ValueError("Option chain time does not match capture")
            start_ms = int(active[0].timestamp()*1000)
            receipt_ms = int(receipt.timestamp()*1000)
            strikes = set()
            minute = at.replace(second=0, microsecond=0)
            if observations is not None and rec["data"]:
                observations[sym]["native"].add(minute)
            for row in rec["data"]:
                k = row["strike_price"]
                if (
                    row.get("underlying_key") != SPOT_TOKENS[sym]
                    or row.get("expiry") != expiry
                    or not isinstance(k, (int, float))
                    or isinstance(k, bool)
                    or not math.isfinite(k)
                    or k <= 0
                    or k in strikes
                ):
                    raise ValueError("Invalid source contract or duplicate strike")
                strikes.add(k)
                if inventory is not None:
                    inventory[sym]["strikes"].add((expiry, k))
                for side in ("call_options", "put_options"):
                    leg = row.get(side)
                    if leg and not re.fullmatch(
                        ("BSE_FO" if sym == "SENSEX" else "NSE_FO") + r"\|\d+", leg["instrument_key"]
                    ):
                        raise ValueError("Unknown option contract identifier")
                    if inventory is not None and leg:
                        kind = "CE" if side == "call_options" else "PE"
                        inventory[sym]["contracts"].add((expiry, k, kind, leg["instrument_key"]))
                    if (observations is not None and leg and minute not in observations[sym]["books"]
                            and timestamped_book(leg, at, start_ms=start_ms, receipt_ms=receipt_ms,
                                                 full_quotes=full_quotes)):
                        observations[sym]["books"].add(minute)
    if not labels and doc["status"] == "partial":
        return None
    if not labels:
        raise ValueError("No verified chains")
    if doc["catalogue"].get("day") != day:
        raise ValueError("Capture catalogue date differs from its chains")
    return at


def read_sessions(directory):
    path = directory / "manifest.json"
    if not path.exists():
        return {}
    doc = read(path)
    if doc["schema"] != 1 or not isinstance(doc["sessions"], list):
        raise ValueError("Invalid replay manifest")
    rows = {(r["symbol"], r["date"]): r for r in doc["sessions"]}
    if len(rows) != len(doc["sessions"]):
        raise ValueError("Duplicate replay session in manifest")
    return rows


def previous_payload(directory, row, name):
    if row["file"] != name:
        raise ValueError("Replay filename differs from its index and date")
    raw = (directory / name).read_bytes()
    if row.get("releaseAsset") is True:
        import requests
        if (not re.fullmatch(r"[a-f0-9]{64}", row["sha256"])
                or raw.replace(b"\r\n", b"\n") != f"volatility-lab-replay-release-v1 {row['sha256']}\n".encode()
                or not re.fullmatch(r"(NIFTY|BANKNIFTY|SENSEX|FINNIFTY|MIDCPNIFTY)-\d{4}-\d{2}-\d{2}\.json", name)):
            raise ValueError("Invalid recorded-session release pointer")
        month = name.removesuffix(".json")[-10:-3]
        asset = name.removesuffix(".json") + "-" + row["sha256"] + ".json.gz"
        url = f"https://github.com/pankagsaini/volatility-lab/releases/download/replay-{month}/{asset}"
        with requests.get(url, stream=True, timeout=(6, 90)) as response:
            response.raise_for_status()
            with gzip.GzipFile(fileobj=response.raw) as compressed:
                raw = compressed.read(128 * 1024 * 1024 + 1)
            if len(raw) > 128 * 1024 * 1024:
                raise ValueError("Oversized recorded-session asset")
    if digest(raw) != row["sha256"]:
        raise ValueError("Existing replay checksum mismatch")
    payload = json.loads(raw)
    points = payload["points"]
    if (
        payload["symbol"] != row["symbol"]
        or payload["date"] != row["date"]
        or len(points) != row["points"]
        or points[0]["at"] != row["first"]
        or points[-1]["at"] != row["last"]
    ):
        raise ValueError("Existing replay metadata mismatch")
    return payload


def migrate_expiry_coverage(directory, hydrate):
    """Recount legacy same-day receipts from the hash-verified original session only."""
    manifest = read(directory / "manifest.json")
    changed = set()
    for row in manifest["sessions"]:
        day, sym = row["date"], row["symbol"]
        previous = row.get("coverageByExpiry", {}).get(day)
        # Legacy receipts used the entire exchange window, inclusive of the
        # final close. A corrected expiring contract always has fewer minutes.
        if not previous or previous["expectedMinutes"] != row.get("coverage", {}).get("expectedMinutes"):
            continue
        window = session_window(day)
        if not window or minute_coverage(window, set(), set(), ())["expectedMinutes"] != previous["expectedMinutes"]:
            raise ValueError(f"Cannot verify legacy expiry window for {sym} {day}")
        if sym not in PRIMARY + SECONDARY or date.fromisoformat(day).isoformat() != day:
            raise ValueError("Invalid legacy replay identity")
        name = f"{sym}-{day}.json"
        if not (directory / name).is_file():
            hydrate(name)
        payload = previous_payload(directory, row, name)
        book = payload if payload["expiry"] == day else payload["otherExpiries"][day]
        if (book["symbol"], book["date"], book["expiry"]) != (sym, day, day):
            raise ValueError("Legacy expiry does not match its recording")
        row["coverageByExpiry"][day] = expiry_coverage(book, window)
        changed.add((day, sym))
    if changed:
        atomic_bytes(directory / "manifest.json", encode(manifest))
    return changed


def reconcile_trade_order(old, point):
    """Drop only a legacy trade time later than its own unchanged quote."""
    if old["source"] != point["source"] or old["source"] == CANDLE:
        return old
    evidence = old.get("quoteEvidence", {})
    after = point.get("quoteEvidence", {})
    cleaned = {}
    for strike, pair in evidence.items():
        if strike not in after or pair == after[strike]:
            continue
        for side, (prior, event) in enumerate(zip(pair, after[strike], strict=True)):
            if (prior and len(prior) == 6 and type(prior[0]) is int and type(prior[1]) is int
                    and prior[0] > prior[1] and event == [None, *prior[1:]]):
                cleaned.setdefault(strike, pair.copy())[side] = event
    return dict(old, quoteEvidence={**evidence, **cleaned}) if cleaned else old


def trade_upgrade(old, point):
    """Only reconcile undated pilot prices when the same capture attests both values."""
    originals = point.get("chainLtp")
    if not originals or old.get("chainLtp") or old["source"] != point["source"]:
        return False
    new_events, previous = point.get("quoteEvidence", {}), old.get("quoteEvidence", {})
    if not previous.keys() <= new_events.keys():
        return False
    chain = [row.copy() for row in point["chain"]]
    indexed = {f"{row[0]:g}": row for row in chain}
    ms = int(stamp(point["at"]).timestamp()*1000)
    for key, prices in originals.items():
        if key not in indexed or len(prices) != 2 or key not in new_events:
            return False
        row = indexed[key]
        for side, offset in enumerate((1, 6)):
            if prices[side] == row[offset]:
                continue
            event = new_events[key][side]
            prior = previous.get(key, [None, None])[side]
            if (not event or type(event[0]) is not int or not 0 <= ms - event[0] <= 120000
                    or (row[offset] or 0) <= 0 or (prior and prior[0] is not None)):
                return False
            row[offset] = prices[side]
    for key, events in previous.items():
        for prior, event in zip(events, new_events[key], strict=True):
            if prior and (not event or prior[1:] != event[1:] or (prior[0] is not None and event != prior)):
                return False
    return (chain == old["chain"] and
            {k: v for k, v in point.items() if k not in ("chainLtp", "quoteEvidence", "chain")} ==
            {k: v for k, v in old.items() if k not in ("quoteEvidence", "chain")})


def merge_expiry(existing, incoming):
    for field in ("date", "symbol", "expiry", "lot"):
        if existing[field] != incoming[field]:
            raise ValueError(f"Cannot combine sessions with different {field}")
    for fee in ("opt_exch", "ipft_opt", "opt_stt", "sebi", "opt_stamp"):
        if existing["rates"][fee] != incoming["rates"][fee]:
            raise ValueError(f"Cannot combine different option fee schedules for {fee}")
    points = {stamp(p["at"]): p for p in existing["points"]}
    if len(points) != len(existing["points"]):
        raise ValueError("Duplicate existing replay time")
    for p in incoming["points"]:
        at = stamp(p["at"])
        old = points.get(at)
        if old is not None:
            old = reconcile_trade_order(old, p)
        if old is None:
            points[at] = p
        elif old["source"] == CANDLE:
            continue  # Preserve independently receipted candles until explicitly reconciled.
        elif existing["symbol"] in SECONDARY and trade_upgrade(old, p):
            points[at] = p
        elif {k: v for k, v in old.items() if k not in ("source", "quoteEvidence")} != {
            k: v for k, v in p.items() if k not in ("source", "quoteEvidence")
        }:
            raise ValueError(f"Conflicting prices for {existing['symbol']} {at.isoformat()}")
        elif p.get("quoteEvidence") and old["source"] == p["source"]:
            evidence = dict(old.get("quoteEvidence", {}))
            for strike, events in p["quoteEvidence"].items():
                if strike in evidence and evidence[strike] != events:
                    # Reimports now withhold pre-session trades. Keep an old,
                    # already stale timestamp only for an otherwise identical
                    # leg. It can never qualify for a two-minute replay mark.
                    before = int(at.timestamp()*1000) - 120000
                    for prior, event in zip(evidence[strike], events, strict=True):
                        if prior == event:
                            continue
                        if (not prior or type(prior[0]) is not int or prior[0] >= before
                                or event != ([None, *prior[1:]] if len(prior) == 6 else None)):
                            raise ValueError(f"Conflicting price-event evidence for {existing['symbol']} at {at.isoformat()}")
                    continue
                evidence[strike] = events
            points[at] = dict(old, quoteEvidence=evidence)
    merged = dict(existing, points=[points[t] for t in sorted(points)])
    if existing.get("hvAsOf") in (None, incoming.get("hvAsOf")):
        for key in ("hvAsOf", "previousClose", "hv10", "hv30"):
            if merged.get(key) is None and incoming.get(key) is not None:
                merged[key] = incoming[key]
    return merged


def combine(existing, incoming):
    """Retain the published default expiry and union every independently captured expiry."""
    merged = {
        **existing.get("otherExpiries", {}),
        existing["expiry"]: {k: v for k, v in existing.items() if k != "otherExpiries"},
    }
    samples = {
        **incoming.get("otherExpiries", {}),
        incoming["expiry"]: {k: v for k, v in incoming.items() if k != "otherExpiries"},
    }
    for expiry, item in samples.items():
        merged[expiry] = merge_expiry(merged[expiry], item) if expiry in merged else item
    result = merged.pop(existing["expiry"])
    if merged:
        result = {**result, "otherExpiries": merged}
    return result


def checked_closes(symbols, day, candles, research):
    closes = published_closes(symbols, candles, research)
    try:
        latest = last_trading_day_on_or_before(date.fromisoformat(day) - timedelta(days=1), include_special=True)
    except CalendarHorizonError:
        latest = None
    for sym, series in closes.items():
        prior = [(d, p) for d, p in series if d <= day]
        if len({d for d, _ in prior}) != len(prior) or any(not math.isfinite(p) or p <= 0 for _, p in prior):
            raise ValueError(f"Invalid published closes for {sym}")
        # Use only a continuous history ending at the immediate prior trading day.
        by_day = dict(prior)
        cursor, window = latest, []
        while cursor and len(window) < 31 and cursor.isoformat() in by_day:
            window.append((cursor.isoformat(), by_day[cursor.isoformat()]))
            try:
                cursor = last_trading_day_on_or_before(cursor - timedelta(days=1), include_special=True)
            except CalendarHorizonError:
                break
        closes[sym] = list(reversed(window))
        if day in by_day:
            closes[sym].append((day, by_day[day]))
    return closes


def atomic_bytes(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as handle:
        try:
            handle.write(data)
            handle.close()
            os.replace(handle.name, path)
        finally:
            Path(handle.name).unlink(missing_ok=True)


def import_sessions(day, group, archive, output, baseline, candles, research, *, now=None, market_windows=None,
                    required_symbols=()):
    """Return verified group coverage. The caller commits this local overlay only on success."""
    target = date.fromisoformat(day)
    now = now or datetime.now(IST)
    if now.utcoffset() is None or target.isoformat() != day:
        raise ValueError("Invalid date or current time")
    group_symbols = GROUPS[group]
    if market_windows is None:
        hours = session_window(target)
        if target in SPLIT_SESSIONS:
            hours = [tuple(datetime.combine(target, t, IST) for t in pair) for pair in SPLIT_SESSIONS[target]]
        market_windows = dict.fromkeys(group_symbols, hours)
    if not market_windows or set(market_windows).difference(group_symbols):
        raise ValueError("Exchange windows must identify open indices in this collector group")
    cutoff = datetime.combine(target, time(16, 30), IST)
    market_windows = {s: trading_periods(window) for s, window in market_windows.items()}
    for periods in market_windows.values():
        if any(start.date() != target for start, _ in periods):
            raise ValueError("Missing or undated exchange session window")
        if now < max(periods[-1][1] + timedelta(minutes=30), cutoff):
            raise ValueError("Requested trading session has not closed")
    # All indices on the same exchange share the same trading session.
    nfo = set(group_symbols) - {"SENSEX"}
    open_nfo = nfo.intersection(market_windows)
    if open_nfo and (open_nfo != nfo or len({tuple(market_windows[s]) for s in open_nfo}) != 1):
        raise ValueError("Inconsistent windows for the same exchange")
    symbols = [s for s in group_symbols if s in market_windows]
    if output.resolve() == baseline.resolve():
        raise ValueError("Use a separate overlay directory")
    old_manifest, overlay = read_sessions(baseline), read_sessions(output)
    if not (baseline / "manifest.json").is_file():
        raise ValueError("Missing baseline manifest")
    files = sorted(archive.glob(day + "_snapshot_*.json.gz"))
    rejected, empty, available, changed, updates, seen = [], [], [], [], {}, set()
    observations = {sym: {"native": set(), "books": set()} for sym in symbols}
    inventory = {sym: {"contracts": set(), "listed": set(), "strikes": set()} for sym in symbols}
    coverage, health_pairs = {}, {}
    closes = checked_closes(symbols, day, candles, research)
    with tempfile.TemporaryDirectory() as tmp:
        raw, result = Path(tmp) / "raw", Path(tmp) / "build"
        raw.mkdir()
        for f in files:
            try:
                observed = inspect_capture(f, day, group, market_windows, now, observations, inventory)
                if observed is None:
                    empty.append(f.name)
                    continue
                if observed in seen:
                    raise ValueError("Duplicate source timestamp")
                seen.add(observed)
                try:
                    os.link(f, raw / f.name)
                except OSError:
                    shutil.copyfile(f, raw / f.name)
            except (ValueError, KeyError, TypeError, EOFError, OSError, OverflowError, AttributeError) as exc:
                rejected.append((f.name, exc))
        if rejected:
            name, cause = rejected[0]
            raise ValueError(f"{len(rejected)} invalid or duplicate capture(s), first: {name}") from cause
        build(raw, result, symbols=symbols, closes=closes, market_windows=market_windows)
        generated = read(result / "manifest.json")
        if any(x.get("unreadableCaptures") for x in generated["excluded"]):
            raise ValueError("The replay exporter encountered unreadable captures")
        excluded = generated["excluded"]
        for row in generated["sessions"]:
            sym, name = row["symbol"], row["file"]
            key = sym, day
            new = previous_payload(result, row, f"{sym}-{day}.json")
            if not any(
                (c[i] or 0) > 0
                for book in [new, *new.get("otherExpiries", {}).values()]
                for p in book["points"]
                for c in p["chain"]
                for i in (1, 6)
            ):
                continue
            available.append(sym)
            source = output if key in overlay else baseline
            known = overlay.get(key, old_manifest.get(key))
            if known:
                old = previous_payload(source, known, name)
                new = combine(old, new)
            books = [new, *new.get("otherExpiries", {}).values()]
            coverage[sym] = minute_coverage(market_windows[sym], **observations[sym],
                                            candle_points=(p for book in books for p in book["points"]))
            by_expiry = {book["expiry"]: expiry_coverage(book, market_windows[sym]) for book in books}
            # The replay manifest and its chosen contract remain unchanged.
            # Only the separate monitor receipt measures the listed front.
            health_pairs[sym] = front_pair_counts(day, inventory[sym]["listed"], by_expiry)
            default = by_expiry[new["expiry"]]
            for key_name in ("nativePoints", "atmTradePairs", "atmBookPairs", "atmTradePairsAt0922"):
                coverage[sym][key_name] = default[key_name]
            if (known and new == old and known.get("coverage") == coverage[sym]
                    and known.get("coverageByExpiry") == by_expiry):
                continue
            points = new["points"]
            data = encode(new)
            entry = dict(
                known or row, sha256=digest(data), points=len(points), first=points[0]["at"], last=points[-1]["at"],
                coverage=coverage[sym], coverageByExpiry=by_expiry,
            )
            # The updated local file contains JSON until the writer independently
            # uploads and verifies its new immutable release object.
            entry.pop("releaseAsset", None)
            if new.get("backfill"):
                native = [p for p in points if p["source"] != CANDLE]
                entry.update(
                    capturePoints=len(native), candlePoints=len(points) - len(native), lastSnapshot=native[-1]["at"]
                )
            updates[output / name] = data
            overlay[key] = entry
            changed.append(sym)
    lost = set(required_symbols).difference(available)
    if lost:
        raise ValueError("Previously verified symbols missing from repair: " + ", ".join(sorted(lost)))
    history_path = output.parent / "historical-prices.json"
    history = read(history_path) if history_path.exists() else {}
    base_history = baseline.parent / "historical-prices.json"
    baseline_prices = read(base_history) if base_history.is_file() else {}
    history_updated = []
    for sym in available:
        close = dict(closes[sym]).get(day)
        if close is None:
            continue
        sources = [prices.get(sym, {}).get(day, {}) for prices in (baseline_prices, history)]
        prior = [x["indexClose"] for x in sources if x.get("indexClose") is not None]
        if any(n != close for n in prior):
            raise ValueError(f"Conflicting daily index close for {sym} on {day}")
        if not prior:
            history.setdefault(sym, {}).setdefault(day, {"marks": {}})["indexClose"] = close
            history_updated.append(sym)
    if history_updated:
        updates[history_path] = encode(history)
    if changed:
        updates[output / "manifest.json"] = encode(
            {"schema": 1, "sessions": [overlay[k] for k in sorted(overlay)], "excluded": []}
        )
    for path, data in updates.items():
        atomic_bytes(path, data)
    return {
        "day": day,
        "group": group,
        "rawFiles": len(files),
        "expectedSymbols": symbols,
        "availableSymbols": available,
        "recoveryProof": {sym: recovery_proof(inventory[sym], market_windows[sym]) for sym in symbols},
        "coverage": {sym: ({**coverage[sym], **health_pairs[sym]} if sym in coverage else
                           minute_coverage(market_windows[sym], **observations[sym], candle_points=()))
                     for sym in symbols},
        "writtenSymbols": changed,
        "missingSymbols": [s for s in symbols if s not in available],
        "rejectedCaptures": rejected,
        "emptyCaptures": empty,
        "excludedExpiries": excluded,
        "historyUpdated": history_updated,
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--day", required=True)
    parser.add_argument("--group", choices=GROUPS, required=True)
    for key in ("archive", "output", "baseline", "candles", "research"):
        parser.add_argument("--" + key, type=Path, required=True)
    print(json.dumps(import_sessions(**vars(parser.parse_args())), sort_keys=True))
