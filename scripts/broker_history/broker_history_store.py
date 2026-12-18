"""Build private, portable Parquet shards from the two brokers' recorded responses."""

import argparse
from collections import Counter, defaultdict
from contextlib import closing
from datetime import date, datetime, timezone, timedelta
from functools import lru_cache
import gzip
import hashlib
import json
import math
import os
from pathlib import Path
import sys
import re
import sqlite3
import tempfile
import zipfile
from urllib.parse import unquote

import pyarrow as pa
import pyarrow.compute as pc
import pyarrow.parquet as pq

# The standalone Dhan downloader also serves the hosted backfill workflow.
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import dhan_options_downloader as dhan


SYMBOLS = {"NIFTY": "NSE_INDEX|Nifty 50", "BANKNIFTY": "NSE_INDEX|Nifty Bank"}
IST = timezone(timedelta(hours=5, minutes=30))
FIRST = date(2021, 11, 27)
START = int(datetime(2021, 11, 27, tzinfo=IST).timestamp())
VERSION = "1"
TEXT, NUM, INT = pa.string(), pa.float64(), pa.int64()
CANDLE_FIELDS = ("open", "high", "low", "close", "volume", "oi")
COLUMNS = {
    "candles": [
        ("symbol", TEXT),
        ("expiry", TEXT),
        ("strike", NUM),
        ("side", TEXT),
        ("instrument", TEXT),
        ("minute", INT),
        *[(f, NUM) for f in CANDLE_FIELDS],
        ("source_file", TEXT),
    ],
    "dhan_spot": [("symbol", TEXT), ("minute", INT), *[(f, NUM) for f in dhan.SPOT_FIELDS], ("source_file", TEXT)],
    "rolling": [
        ("symbol", TEXT),
        ("cycle", TEXT),
        ("ordinal", INT),
        ("selector", TEXT),
        ("side", TEXT),
        ("minute", INT),
        *[(f, NUM) for f in dhan.OPTION_FIELDS],
        ("source_file", TEXT),
    ],
    "quotes": [
        ("symbol", TEXT),
        ("expiry", TEXT),
        ("strike", NUM),
        ("side", TEXT),
        ("instrument", TEXT),
        ("iv_time_us", INT),
        ("book_time_us", INT),
        ("captured_us", INT),
        ("received_only", pa.bool_()),
        ("spot", NUM),
        ("iv_pct", NUM),
        ("bid", NUM),
        ("ask", NUM),
        ("bid_qty", NUM),
        ("ask_qty", NUM),
        ("capture_status", TEXT),
        ("source_file", TEXT),
    ],
    "chain_oi": [
        ("symbol", TEXT),
        ("expiry", TEXT),
        ("strike", NUM),
        ("side", TEXT),
        ("minute", INT),
        ("observed_us", INT),
        ("oi", NUM),
    ],
    "session_calendar": [("symbol", TEXT), ("session_day", TEXT), ("cycle", TEXT), ("ordinal", INT), ("expiry", TEXT)],
    "expiries": [
        ("symbol", TEXT),
        ("expiry", TEXT),
        ("weekly", pa.bool_()),
        ("listed_in_expired_calendar", pa.bool_()),
    ],
    "dhan_coverage": [
        ("symbol", TEXT),
        ("window_start", TEXT),
        ("end_exclusive", TEXT),
        ("selector", TEXT),
        ("reported_rows", INT),
        ("positive_iv", INT),
        ("missing_strike", INT),
        ("missing_spot_minutes", INT),
        ("off_spot_minutes", INT),
    ],
    "forwards": [
        ("symbol", TEXT),
        ("expiry", TEXT),
        ("instrument", TEXT),
        ("feed_us", INT),
        ("received_us", INT),
        ("bid", NUM),
        ("ask", NUM),
        ("source_file", TEXT),
    ],
}


def sha(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def valid_number(x):
    return x if type(x) in (int, float) and math.isfinite(x) else None


@lru_cache(maxsize=200000)
def stamp_us(text):
    if not isinstance(text, str):
        raise ValueError("missing timestamp")
    parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
    if parsed.tzinfo is None:
        raise ValueError("timestamp lacks timezone")
    return round(parsed.timestamp() * 1000000)


def _reject_nonfinite(_):
    raise ValueError("non-finite JSON number")


def _finite_float(value):
    number = float(value)
    if not math.isfinite(number):
        raise ValueError("non-finite JSON number")
    return number


def _unique_fields(pairs):
    obj = {}
    for key, value in pairs:
        if key in obj:
            raise ValueError("duplicate JSON key in archive")
        obj[key] = value
    return obj


def load_archive_json(raw):
    """Preserve UTF-8 input and fail the entire member on ambiguous JSON."""
    if isinstance(raw, (bytes, bytearray)):
        raw = raw.decode("utf-8")
    return json.loads(raw, parse_constant=_reject_nonfinite, parse_float=_finite_float,
                      object_pairs_hook=_unique_fields)


def revision(items):
    # Version 1 hashes compact, insertion-ordered UTF-8 metadata.
    encoded = json.dumps([VERSION, *items], ensure_ascii=False, allow_nan=False, separators=(",", ":"))
    return hashlib.sha256(encoded.encode("utf-8")).hexdigest()


def quote_revision(items):
    return revision(["chain-books-v2", *items])


def write_shard(out, kind, name, source_hash, produce):
    folder = out / kind
    folder.mkdir(parents=True, exist_ok=True)
    dest = folder / (name + ".parquet")
    if dest.is_file() and pq.read_metadata(dest).metadata.get(b"input_sha256") == source_hash.encode():
        return
    schema = pa.schema(COLUMNS[kind])
    stats = Counter()
    with tempfile.TemporaryDirectory(dir=folder) as tmp:
        path = Path(tmp) / "shard.parquet"
        with pq.ParquetWriter(path, schema, compression="zstd") as writer:

            def write(columns):
                table = pa.Table.from_pydict(dict(zip(schema.names, columns, strict=True)), schema=schema)
                if table.num_rows:
                    writer.write_table(table)
                    stats["rows"] += table.num_rows

            produce(write, stats)
            writer.add_key_value_metadata(
                {"input_sha256": source_hash, "schema_version": VERSION, "counts": json.dumps(stats, sort_keys=True)}
            )
        if pq.read_metadata(path).num_rows != stats["rows"]:
            raise ValueError("Parquet row count differs")
        os.replace(path, dest)
    print(kind, name, dict(stats), flush=True)


def repeat(value, count, dtype):
    return pa.repeat(pa.scalar(value, type=dtype), count)


def candle_rows(write, stats, symbol, expiry, strike, side, key, candles, source, left, right):
    if not candles:
        return
    if symbol not in SYMBOLS or not key or (side in ("CE", "PE") and (not expiry or not strike or strike <= 0)):
        raise ValueError("incomplete contract identity")
    columns = list(zip(*candles, strict=True))
    if len(columns) != 7:
        raise ValueError("unexpected one-minute candle columns")
    raw_times = [stamp_us(t) for t in columns[0]]
    if any(t % 60000000 for t in raw_times):
        raise ValueError("non-minute candle timestamp")
    minutes = pa.array([t // 1000000 for t in raw_times], type=INT)
    if expiry:
        right = min(right, day_start(expiry) + 86400)
    in_range = pc.and_(pc.greater_equal(minutes, max(left, START)), pc.less(minutes, right))
    usable = in_range
    prices = []
    for values in columns[1:]:
        try:
            numbers = pa.array(values)
            if not (
                pa.types.is_integer(numbers.type)
                or pa.types.is_floating(numbers.type)
                or pa.types.is_null(numbers.type)
            ):
                raise ValueError("unexpected numeric column type")
            numbers = pc.cast(numbers, NUM)
        except (ValueError, TypeError, OverflowError):
            # Retain the original row-level quality rule for a malformed heterogeneous column.
            bad = pa.array([v is not None and valid_number(v) is None for v in values])
            usable = pc.and_(usable, pc.invert(bad))
            numbers = pa.array([valid_number(v) for v in values], type=NUM)
        prices.append(numbers)
    o, h, l, c, v, oi = prices
    for price in (o, h, l, c):
        usable = pc.and_(usable, pc.fill_null(pc.is_finite(price), False))
    for val in (v, oi):
        usable = pc.and_(usable, pc.fill_null(pc.and_(pc.is_finite(val), pc.greater_equal(val, 0)), True))
    for test in (
        pc.greater_equal(l, 0),
        pc.less_equal(l, o),
        pc.less_equal(l, c),
        pc.greater_equal(h, o),
        pc.greater_equal(h, c),
    ):
        usable = pc.and_(usable, pc.fill_null(test, False))
    inside = pc.sum(pc.cast(in_range, INT)).as_py()
    n = pc.sum(pc.cast(usable, INT)).as_py()
    stats["outside_scope"] += len(candles) - inside
    stats["invalid_candles"] += inside - n
    if n:
        arrays = [minutes, *prices] if n == len(candles) else [pc.filter(a, usable) for a in (minutes, *prices)]
        write(
            [repeat(x, n, t) for x, t in [(symbol, TEXT), (expiry, TEXT), (strike, NUM), (side, TEXT), (key, TEXT)]]
            + arrays
            + [repeat(source, n, TEXT)]
        )


def day_start(day):
    return int(datetime.combine(date.fromisoformat(day), datetime.min.time(), IST).timestamp())


def broker_expiries(z, rows, out):
    entries = defaultdict(set)
    listed = defaultdict(set)
    for kind, name, _, _ in rows:
        obj = load_archive_json(gzip.decompress(z.read(name)))
        if obj.get("provider") != "Upstox":
            raise ValueError("unexpected contract catalogue provider")
        sym = obj["meta"]["symbol"]
        if kind == "expiries" and obj["path"] == "/v2/expired-instruments/expiries":
            listed[sym].update(date.fromisoformat(d).isoformat() for d in obj["data"])
        elif kind == "contracts":
            for contract in obj["data"]:
                d, flag = contract["expiry"], contract.get("weekly")
                if contract.get("underlying_key") == SYMBOLS[sym] and type(flag) is bool:
                    entries[sym, d].add(flag)
    records = [
        (sym, d, next(iter(flags)) if len(flags) == 1 else None, d in listed[sym])
        for sym, d in sorted(set(entries) | {(s, d) for s, v in listed.items() for d in v})
        for flags in [entries[sym, d]]
    ]
    write_shard(out, "expiries", "upstox", revision(records), lambda write, stats: write(zip(*records)))


def build_candles(archive, queue, out, symbol_only=None, session_range=None):
    groups = defaultdict(list)
    with closing(sqlite3.connect(queue.resolve().as_uri() + "?mode=ro&immutable=1", uri=True)) as db:
        for kind, file, raw, count in db.execute(
            "select kind,file,meta,rows from jobs where state='done' and kind in ('minute','expiries','contracts') order by file"
        ):
            meta = load_archive_json(raw)
            if (
                kind == "minute"
                and session_range
                and (meta["start"] >= session_range[1] or meta["end"] < session_range[0])
            ):
                continue
            group = (
                "catalogue"
                if kind != "minute"
                else meta["symbol"] + "_" + str(meta.get("contract", {}).get("expiry") or meta["start"])[:7]
            )
            groups[group].append((kind, Path(file).name, meta, count))
    with zipfile.ZipFile(archive) as z:
        broker_expiries(z, groups.pop("catalogue"), out)
        for group, rows in sorted(groups.items()):
            if symbol_only and not group.startswith(symbol_only + "_"):
                continue
            fingerprint = revision(
                [(name, z.getinfo(name).CRC, z.getinfo(name).file_size, n, meta) for _, name, meta, n in rows]
            )

            if session_range:
                fingerprint = revision([fingerprint, session_range])

            def produce(write, stats):
                for _, name, meta, n in rows:
                    obj = load_archive_json(gzip.decompress(z.read(name)))
                    if (
                        obj["provider"] != "Upstox"
                        or obj["meta"] != meta
                        or not re.search(r"/(?:1minute|minutes/1)/", obj["path"])
                        or meta["key"] not in unquote(obj["path"]).split("/")
                    ):
                        raise ValueError("source disagrees with Upstox minute job: " + name)
                    c = meta.get("contract", {})
                    sym = meta["symbol"]
                    key = meta["key"]
                    side = c.get("instrument_type", "SPOT")
                    if (
                        side not in ("CE", "PE", "SPOT")
                        or (c and (c.get("instrument_key") != key or c.get("underlying_key") != SYMBOLS[sym]))
                        or (not c and key != SYMBOLS[sym])
                    ):
                        stats["outside_instrument_scope"] += 1
                        continue
                    candles = obj["data"]["candles"]
                    if len(candles) != n:
                        raise ValueError("source count disagrees with captured candles: " + name)
                    candle_rows(
                        write,
                        stats,
                        sym,
                        c.get("expiry"),
                        c.get("strike_price"),
                        side,
                        key,
                        candles,
                        name,
                        max(day_start(meta["start"]), day_start(session_range[0]))
                        if session_range
                        else day_start(meta["start"]),
                        min(day_start(meta["end"]) + 86400, day_start(session_range[1]))
                        if session_range
                        else day_start(meta["end"]) + 86400,
                    )

            write_shard(out, "candles", group, fingerprint, produce)


def window_order(name):
    symbol, start, end = Path(name).name.removesuffix(".parquet").removesuffix(".zip").split("_")
    return date.fromisoformat(start), date.fromisoformat(end), tuple(SYMBOLS).index(symbol)


def build_dhan(path, out):
    _build_dhan_window(path, out, pilot=False)


def build_pilot_evidence(path, out):
    """Build calibration evidence in a separate scratch store, outside annual releases."""
    _build_dhan_window(path, out, pilot=True)


def _build_dhan_window(path, out, *, pilot):
    sym, left, right = path.stem.split("_")
    l, r = date.fromisoformat(left), date.fromisoformat(right)
    periods = [(date(2026, 11, 16), date(2026, 11, 24))] if pilot else dhan.windows(dhan.START, dhan.END)
    if sym not in SYMBOLS or (l, r) not in periods:
        raise ValueError("unexpected Dhan archive name")
    scope = list(dhan.series(sym, l, r, pilot))

    def produce(write, stats):
        with zipfile.ZipFile(path) as z:
            manifest = load_archive_json(z.read("manifest.json"))
            if manifest["plan_hash"] != dhan.digest(
                json.dumps([dhan.VERSION, scope], sort_keys=True).encode()
            ) or sorted(z.namelist()) != sorted(["manifest.json"] + [s + ".json" for s, _, _ in scope]):
                raise ValueError("Dhan archive membership or plan mismatch")
            for selector, endpoint, req in scope:
                data = z.read(selector + ".json")
                if dhan.digest(data) != manifest["sha256"][selector]:
                    raise ValueError("Dhan series digest mismatch: " + selector)
                obj = load_archive_json(data)
                if obj["provider"] != "Dhan" or obj["endpoint"] != endpoint or obj["request"] != req:
                    raise ValueError("Dhan series identity mismatch: " + selector)
                d, _ = dhan.normalize_candles(obj["response"], endpoint, req)
                measured = dhan.measure_candles(d, endpoint, req)
                declared = manifest["coverage"][selector]
                if any(declared.get(k) != v for k, v in measured.items() if k in declared):
                    raise ValueError("Dhan coverage disagrees with recorded data: " + selector)
                if selector == "spot":
                    continue
                side = "CE" if req["drvOptionType"] == "CALL" else "PE"
                n = len(d["timestamp"])
                write(
                    [
                        repeat(x, n, t)
                        for x, t in [
                            (sym, TEXT),
                            (req["expiryFlag"], TEXT),
                            (req["expiryCode"], INT),
                            (selector, TEXT),
                            (side, TEXT),
                        ]
                    ]
                    + [d["timestamp"]]
                    + [d[f] for f in dhan.OPTION_FIELDS]
                    + [repeat(path.name, n, TEXT)]
                )

    signature = sha(path)
    write_shard(out, "rolling", path.stem, signature, produce)

    def spot(write, stats):
        with zipfile.ZipFile(path) as z:
            selector, endpoint, req = scope[0]
            raw = z.read("spot.json")
            manifest = load_archive_json(z.read("manifest.json"))
            if selector != "spot" or dhan.digest(raw) != manifest["sha256"]["spot"]:
                raise ValueError("Dhan spot digest mismatch")
            obj = load_archive_json(raw)
            if obj["provider"] != "Dhan" or obj["endpoint"] != endpoint or obj["request"] != req:
                raise ValueError("Dhan spot series identity mismatch")
            d, _ = dhan.normalize_candles(obj["response"], endpoint, req)
            dhan.measure_candles(d, endpoint, req)
            n = len(d["timestamp"])
            write([repeat(sym, n, TEXT), d["timestamp"], *[d[f] for f in dhan.SPOT_FIELDS], repeat(path.name, n, TEXT)])

    write_shard(out, "dhan_spot", path.stem, signature, spot)

    def coverage(write, stats):
        with zipfile.ZipFile(path) as z:
            manifest = load_archive_json(z.read("manifest.json"))
        metrics = manifest["coverage"]
        if set(metrics) != {key for key, _, _ in scope}:
            raise ValueError("incomplete Dhan coverage manifest")
        records = [
            (
                sym,
                left,
                right,
                key,
                rec["rows"],
                rec["positive_iv"],
                rec["missing_strike"],
                rec.get("missing_spot_minutes"),
                rec.get("off_spot_minutes"),
            )
            for key, rec in metrics.items()
            if key != "spot"
        ]
        write(zip(*records))

    write_shard(out, "dhan_coverage", path.stem, signature, coverage)


def quote_records(obj, source, stats):
    if (
        obj.get("provider") != "Upstox"
        or obj.get("mode") != "snapshot"
        or obj.get("status") not in ("complete", "partial")
    ):
        stats["excluded_documents"] += 1
        return
    for rec in obj.get("records", []):
        sym, _, expiry = rec.get("label", "").partition("|")
        if sym not in SYMBOLS or not isinstance(rec.get("data"), list):
            continue
        received = stamp_us(rec["retrieved_at"])
        chain = stamp_us(rec.get("chain_retrieved_at") or rec["retrieved_at"])
        if (
            datetime.fromtimestamp(chain / 1e6, IST).date().isoformat() != obj["day"]
            or date.fromisoformat(expiry) < date.fromisoformat(obj["day"])
            or chain > received
        ):
            stats["invalid_chain_time"] += 1
            continue
        for row in rec["data"]:
            strike = valid_number(row.get("strike_price"))
            spot = valid_number(row.get("underlying_spot_price"))
            if row.get("expiry") != expiry or row.get("underlying_key") != SYMBOLS[sym] or not strike or strike <= 0:
                stats["invalid_identity"] += 1
                continue
            for side, label in [("CE", "call_options"), ("PE", "put_options")]:
                leg = row.get(label) or {}
                key = leg.get("instrument_key")
                if not isinstance(key, str) or not key.startswith("NSE_FO|"):
                    continue
                market = leg.get("market_data") or leg.get("chain_market_data") or {}
                iv = valid_number((leg.get("option_greeks") or {}).get("iv"))
                observed = market.get("quote_timestamp")
                try:
                    book = stamp_us(observed) if observed else chain
                except (TypeError, ValueError):
                    book = None
                yield (
                    sym,
                    expiry,
                    strike,
                    side,
                    key,
                    chain,
                    book,
                    received,
                    not bool(observed),
                    spot,
                    iv,
                    *(valid_number(market.get(f)) for f in ("bid_price", "ask_price", "bid_qty", "ask_qty")),
                    obj["status"],
                    source,
                )


def forward_records(obj, source):
    if obj.get("provider") != "Upstox" or obj.get("mode") != "snapshot":
        return
    catalogue = obj.get("catalogue") or {}
    if catalogue.get("day") != obj.get("day"):
        return
    contracts = {}
    for sym, index in catalogue.get("indices", {}).items():
        if sym in SYMBOLS:
            for fut in index.get("futures", []):
                contracts[fut["instrument_key"]] = (sym, fut["expiry"])
    for rec in obj.get("records", []):
        if rec.get("label") != "quotes" or not isinstance(rec.get("data"), dict):
            continue
        received = stamp_us(rec["retrieved_at"])
        for q in rec["data"].values():
            key = q.get("instrument_token")
            if key not in contracts or not q.get("timestamp"):
                continue
            feed = stamp_us(q["timestamp"])
            sym, expiry = contracts[key]
            depth = q.get("depth") or {}
            buy = (depth.get("buy") or [{}])[0]
            sell = (depth.get("sell") or [{}])[0]
            bid, ask = valid_number(buy.get("price")), valid_number(sell.get("price"))
            if (
                expiry >= obj["day"]
                and feed // 60000000 == received // 60000000
                and feed <= received
                and bid
                and ask
                and 0 < bid < ask
                and (valid_number(buy.get("quantity")) or 0) > 0
                and (valid_number(sell.get("quantity")) or 0) > 0
            ):
                yield sym, expiry, key, feed, received, bid, ask, source


def calendar_records(obj):
    catalogue = obj.get("catalogue") or {}
    if obj.get("provider") != "Upstox" or obj.get("mode") != "snapshot" or catalogue.get("day") != obj.get("day"):
        return
    day = catalogue["day"]
    for symbol, scope in catalogue.get("indices", {}).items():
        if symbol not in SYMBOLS:
            continue
        expiries = scope.get("option_expiries") or []
        futures = {f["expiry"] for f in scope.get("futures", []) if f.get("instrument_key", "").startswith("NSE_FO|")}
        if not futures or not expiries or expiries != sorted(set(expiries)) or min(expiries) < day:
            continue
        for cycle in dhan.OPTION_CYCLES[symbol]:
            dates = expiries if cycle == "WEEK" else [e for e in expiries if e in futures]
            for rank, e in enumerate(dates[:3], 1):
                yield symbol, day, cycle, rank, e


def chain_oi_records(obj):
    if (
        obj.get("mode") != "snapshot"
        or obj.get("provider") != "Upstox"
        or obj.get("status") not in ("complete", "partial")
    ):
        return
    for rec in obj.get("records", []):
        sym, _, expiry = rec.get("label", "").partition("|")
        if sym not in SYMBOLS or not isinstance(rec.get("data"), list):
            continue
        at = stamp_us(rec.get("chain_retrieved_at") or rec["retrieved_at"])
        if datetime.fromtimestamp(at / 1e6, IST).date().isoformat() != obj["day"] or expiry < obj["day"]:
            continue
        for row in rec["data"]:
            strike = valid_number(row.get("strike_price"))
            if row.get("underlying_key") != SYMBOLS[sym] or row.get("expiry") != expiry or not strike or strike <= 0:
                continue
            for side, label in (("CE", "call_options"), ("PE", "put_options")):
                leg = row.get(label) or {}
                if not str(leg.get("instrument_key", "")).startswith("NSE_FO|"):
                    continue
                market = leg.get("chain_market_data") or leg.get("market_data") or {}
                oi = valid_number(market.get("oi"))
                if oi and oi > 0:
                    yield sym, expiry, strike, side, at // 60000000 * 60, at, oi


def build_quotes(paths, day, out):
    # Fingerprint immutable source bytes. Keep empty/malformed captures visible in the coverage report.
    documents = [(p, sha(p)) for p in sorted(paths)]

    def produce(write, stats, kind):
        seen = set()
        calendar = set()
        for p, digest in documents:
            if digest in seen:
                stats["identical_documents"] += 1
                continue
            seen.add(digest)
            try:
                obj = load_archive_json(gzip.decompress(p.read_bytes()))
                if obj.get("day") != day:
                    raise ValueError("capture day mismatch")
                if kind == "session_calendar":
                    calendar.update(calendar_records(obj))
                    continue
                if kind == "chain_oi":
                    rows = list(chain_oi_records(obj))
                else:
                    rows = list(quote_records(obj, p.name, stats) if kind == "quotes" else forward_records(obj, p.name))
            except (OSError, EOFError, ValueError, KeyError, TypeError, OverflowError):
                stats["invalid_documents"] += 1
                stats["invalid_file:" + p.name] += 1
                print("Invalid capture", p.name, flush=True)
                continue
            if rows:
                write(zip(*rows))

        if calendar:
            write(zip(*sorted(calendar)))

    fingerprint = quote_revision([(p.name, d) for p, d in documents])
    for kind in ("quotes", "forwards", "session_calendar", "chain_oi"):
        write_shard(out, kind, day, fingerprint, lambda write, stats: produce(write, stats, kind))


def build_extra(path, out):
    def produce(write, stats):
        def ingest(raw, name):
            obj = load_archive_json(gzip.decompress(raw))
            if obj.get("provider") == "Upstox" and obj.get("type") == "1minute_historical_session":
                left = day_start(obj["day"])
                for sym, key in SYMBOLS.items():
                    if key in obj["instruments"]:
                        candle_rows(
                            write,
                            stats,
                            sym,
                            None,
                            None,
                            "SPOT",
                            key,
                            obj["instruments"][key],
                            name,
                            left,
                            left + 86400,
                        )
                return
            if (
                obj.get("provider") != "Upstox"
                or obj.get("interval") != "1 minute"
                or obj.get("fields") != ["timestamp", "open", "high", "low", "close", "volume", "open_interest"]
            ):
                raise ValueError("unknown Upstox candle batch")
            left = day_start(obj["day"])
            for i in obj["instruments"]:
                if "chain" not in i:
                    for sym, key in SYMBOLS.items():
                        if i.get("key") == key:
                            candle_rows(
                                write, stats, sym, None, None, "SPOT", key, i["candles"], name, left, left + 86400
                            )
                    continue
                sym, expiry = i["chain"].split("|")
                side = {"call": "CE", "put": "PE"}[i["side"]]
                candle_rows(
                    write, stats, sym, expiry, i["strike"], side, i["key"], i["candles"], name, left, left + 86400
                )

        if path.suffix == ".zip":
            with zipfile.ZipFile(path) as z:
                for n in z.namelist():
                    if n.endswith(".json.gz"):
                        ingest(z.read(n), path.name + "/" + n)
        else:
            ingest(path.read_bytes(), path.name)

    name = path.name if "_1minute_consolidated_" in path.name else path.parent.name + "_" + path.name
    write_shard(out, "candles", name, sha(path), produce)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--archive", type=Path)
    parser.add_argument("--queue", type=Path)
    parser.add_argument("--symbol", choices=sorted(SYMBOLS))
    parser.add_argument("--dhan", type=Path)
    parser.add_argument("--upstox", type=Path)
    parser.add_argument("--day")
    args = parser.parse_args()
    if args.archive:
        if not args.queue:
            parser.error("--archive requires its Upstox --queue")
        build_candles(args.archive, args.queue, args.out, args.symbol)
    if args.dhan:
        paths = (
            [args.dhan]
            if args.dhan.is_file()
            else sorted(args.dhan.glob("*_????-??-??_????-??-??.zip"), key=window_order)
        )
        for p in paths:
            build_dhan(p, args.out)
    if args.upstox:
        by_day = defaultdict(list)
        for p in args.upstox.glob((args.day or "????-??-??") + "_snapshot_*.json.gz"):
            by_day[p.name[:10]].append(p)
        for day, paths in sorted(by_day.items()):
            build_quotes(paths, day, args.out)
        for p in sorted((args.upstox / "historical_candles").glob((args.day or "*") + "/*")):
            if p.name.endswith((".json.gz", ".zip")):
                build_extra(p, args.out)
        for p in sorted(args.upstox.glob((args.day or "????-??-??") + "_1minute_consolidated_*.json.gz")):
            build_extra(p, args.out)


if __name__ == "__main__":
    main()
