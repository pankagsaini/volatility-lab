"""Build one private verified session index per underlying, reusing immutable originals."""
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
import gzip
from hashlib import sha256
import json
import os
import re
import subprocess
import time

import requests

from scripts import reconcile_snapshots as a, snapshot_books as books
from scripts.replay_capture_source import existing_archive_token
from scripts.retention_proof import key_proof

DRIVE = "https://www.googleapis.com/drive/v3/files"
START = "2026-12-17"


def enabled(day):
    return day >= START and os.environ.get("VL_CAPTURE_SOURCE") == "cloudflare"


def check_raw_chain(doc, sym, exp, rec, reference):
    """A failed quote request can still have a dated, unmodified Upstox chain."""
    a.check(doc.get("provider") == "Upstox" and doc.get("mode") == "snapshot"
            and doc.get("feed") == "index-pilot" and doc.get("status") == "partial")
    a.check(not any(r.get("label") == rec["label"] or (r.get("label") == "quotes" and r.get("data"))
                    for r in doc["records"]))
    a.check(not any(r.get("label") == rec["label"] for r in (doc.get("option_only") or {}).get("records", [])))
    a.check(rec["label"] == sym+"|"+exp and a.date.fromisoformat(exp).isoformat() == exp >= doc["day"])
    # Require independent identity for every available leg, even away from
    # ATM. A transport failure never supplies time-stamped order-book proof.
    for row in rec["data"]:
        for key, side in zip(a.SIDES, ("CE", "PE"), strict=True):
            leg = row.get(key)
            if leg is None:
                continue
            a.contract_reference.verify_leg(reference, doc["day"], leg["instrument_key"],
                                            sym, exp, row["strike_price"], side)
            md = leg.get("market_data") or {}
            a.check(isinstance(md, dict) and "quote_source" not in md and "quote_timestamp" not in md)


def include_siblings(doc, group, day):
    """Use complete private sibling chains only with independent same-day IDs.

    Never turn stale-index evidence, option-only quotes or an incomplete
    symbol into a public complete capture. The source file stays unchanged.
    """
    extra = doc.get("archive_only")
    reference = a.contract_reference.current.get()
    if (group != "secondary" or not extra or not reference or reference["day"] != day
            or doc.get("day") != day or doc.get("catalogue", {}).get("day") != day):
        return doc
    indices = dict(doc["catalogue"]["indices"])
    records = list(doc["records"])
    for sym, spec in extra["indices"].items():
        if sym not in a.GROUPS[group] or sym in indices:
            continue
        group_rows = [r for r in extra["records"] if r["label"].startswith(sym+"|")]
        if len({r["label"] for r in group_rows}) != len(group_rows):
            continue
        for rec in group_rows:
            if rec.get("reason") not in ("incomplete_expiries", "quote_transport"):
                continue
            try:
                exp = rec["label"].split("|")[1]
                start, end = (books.millis(rec[k]) for k in ("chain_retrieved_at","retrieved_at"))
                a.check(start <= end and start//60000 == end//60000 and rec["retrieved_at"] == doc["retrieved_at"])
                a.check(a.as_time(start).date().isoformat() == day and exp in spec["option_expiries"])
                a.inspect_chain(sym, exp, rec["data"], day=day)
                if rec["reason"] == "quote_transport":
                    check_raw_chain(doc, sym, exp, rec, reference)
            except a.BAD:
                continue
            records.append(rec)
            indices[sym] = spec
    return dict(doc, records=records, catalogue=dict(doc["catalogue"], indices=indices))


def original(doc, path, group, native, day):
    """Index separately so an unrelated partial capture cannot replace a good chain."""
    doc = include_siblings(doc, group, day)
    own = {s: books.Original() for s in a.GROUPS[group]}
    a.scan_google(doc, day, group, own)
    for symbol, data in own.items():
        dest = native[symbol]
        spec = doc.get("catalogue", {}).get("indices", {}).get(symbol, {})
        if doc.get("catalogue", {}).get("day") == day:
            for exp in spec.get("option_expiries", []):
                if isinstance(exp, str) and exp >= day and a.date.fromisoformat(exp).isoformat() == exp:
                    contract = (spec.get("contracts") or {}).get(exp) or {}
                    lot = (spec.get("option_lot_sizes") or {}).get(exp) or contract.get("lot_size")
                    dest.spec[exp] = lot or dest.spec.get(exp)
        for key, info in data.items():
            if key not in dest or info[1]:
                dest[key] = info
                dest.paths[key] = path
                dest.grids[key] = data.grids.get(key, {})
                dest.books.discard(key)
                if key in data.books:
                    dest.books.add(key)
        for t, futures in data.futures.items():
            key = t, "reference"
            if key in data.books:
                dest.futures[t] = futures
                dest.paths[key] = path
                dest.books.add(key)


def download(day, sym, db, folder):
    # Drive contains immutable two-minute gzip blocks. A D1 receipt alone is
    # insufficient. Recompute every SHA and require an unbroken slot sequence.
    root = os.environ["VL_D1_ARCHIVE_FOLDER"]
    a.check(re.fullmatch(r"[\w-]+", root))
    auth = {"Authorization": "Bearer " + existing_archive_token()}
    index = {}
    def get(path="", *, alternate=None, **params):
        for attempt in range(4):
            try:
                r = requests.get(DRIVE+path, headers=auth, params=params, timeout=(10, 50), allow_redirects=False)
                if r.status_code == 200:
                    return r
                if r.status_code == 404 and alternate and attempt < 3:
                    path, alternate = alternate, None
                    continue
                if r.status_code not in (429, 500, 502, 503, 504):
                    raise RuntimeError(f"Archive HTTP {r.status_code}")
            except requests.RequestException:
                pass
            time.sleep(2 ** attempt)
        raise RuntimeError("Archive unavailable")
    token = None
    while True:
        page = get(q=f"'{root}' in parents and trashed=false and name contains '{day}-{sym}-'",
                   fields="files(id,name,size,sha256Checksum,shared,ownedByMe,trashed),nextPageToken,incompleteSearch",
                   pageSize=1000, pageToken=token).json()
        a.check(not page.get("incompleteSearch"))
        for item in page.get("files", []):
            # Same-name concurrent creates may leave private byte-identical copies.
            # Reject any conflict across pages, then fetch one stable ID by hash.
            name = item["name"]
            a.check(item.get("ownedByMe") is True and item.get("shared") is False and item.get("trashed") is False
                    and re.fullmatch(r"[\w-]+", item["id"]) and re.fullmatch(r"[a-f0-9]{64}", item["sha256Checksum"])
                    and re.fullmatch(r"[1-9][0-9]*", str(item["size"])))
            if name in index:
                previous = index[name]
                a.check(previous["sha256Checksum"] == item["sha256Checksum"]
                        and str(previous["size"]) == str(item["size"]))
                previous["copies"].add(item["id"])
            else:
                index[name] = dict(item, copies={item["id"]})
        token = page.get("nextPageToken")
        if not token:
            break

    def fetch(file):
        name, digest = file["name"], file["hash"]
        item = index[name]
        a.check(re.fullmatch(r"[\w-]+", item["id"]) and re.fullmatch(r"[a-f0-9]{64}", digest)
                and item["sha256Checksum"] == digest and int(item["size"]) == file["size"] < 5_000_000)
        # Stay inside the same four-attempt limit. Never retry a content mismatch.
        copies = sorted(item["copies"])
        alternate = "/" + copies[1] if len(copies) > 1 else None
        raw = get("/"+copies[0], alternate=alternate, alt="media").content
        a.check(len(raw) == file["size"] and sha256(raw).hexdigest() == digest)
        return raw

    result = db.read(sym, "SELECT data FROM daily WHERE id=?", ["d1-export/v1/"+day])
    state = json.loads(result[0]["data"]) if result else {}
    if not state.get("done"):
        raise RuntimeError("Cloudflare export still pending")
    receipt = state["receipt"]
    a.check(receipt["name"] == f'{day}-{sym}-manifest-{receipt["hash"]}.json')
    manifest = json.loads(fetch(receipt))
    a.check(manifest["day"] == day and manifest["symbol"] == sym and manifest["source"] == "Upstox via Cloudflare")
    def save(file):
        a.check(re.fullmatch(day+"-"+sym+r"-\d{4}-"+file["hash"]+r"\.vl1", file["name"]))
        raw = fetch(file)
        (folder/file["name"]).write_bytes(raw)
    with ThreadPoolExecutor(6) as pool:
        list(pool.map(save, manifest["files"]))
    return receipt, manifest


def unpack(raw, sym, day, dates, cutoff, slots, receipt=None):
    header, sep, data = raw.partition(b"\n")
    doc = json.loads(header)
    a.check(sep and doc["schema"] == 1 and doc["symbol"] == sym and doc["day"] == day
            and doc["broker"] == "Upstox" and doc["via"] == "Cloudflare"
            and doc["dates"] == dates and doc["cutoff"] == cutoff and doc["times"] == slots)
    result = defaultdict(dict)
    offset = 0
    for row in doc["entries"]:
        size, kind = row.pop("size"), row.pop("kind")
        a.check(kind in ("chain", "book") and row.pop("offset") == offset and size > 0)
        key = kind, row.get("label" if kind == "book" else "expiry")
        t = row["minute"]
        a.check(t in slots and key not in result[t] and row["symbol"] == sym
                and t <= row["requested_ms"] <= row["received_ms"] < t + a.MIN)
        row["body"] = data[offset:offset+size].hex()
        result[t][key] = row
        offset += size
    a.check(offset == len(data))
    if receipt is not None:
        # Original sealed VL1 files predate k2. Check the contents of those
        # files against both copies of the group counts as well.
        stats = receipt["stats"]
        a.check(doc.get("stats") == stats and stats["expected"] == len(slots))
        if "k2" in receipt:
            a.check(receipt["k2"] == key_proof(slots, cutoff, dates, stats))
        complete = {"chain": 0, "book": 0}
        for t in slots:
            active = {d for d in dates if d > day or t < cutoff}
            for kind, expected in (("chain", active), ("book", active | {"reference"})):
                found = {label for category, label in result[t] if category == kind}
                # Older exports may retain a same-day row after expiry.
                # Preserve it without counting it toward active coverage.
                extra = {day} if "k2" not in receipt and day in dates and t >= cutoff else set()
                a.check(found <= expected | extra)
                complete[kind] += expected <= found
        a.check(stats["chains"] == complete["chain"] and stats["books"] == complete["book"])
    for row in doc["iv"]:
        t, key = row["minute"], ("iv", row["expiry"])
        a.check(t in slots and key not in result[t])
        result[t][key] = row
    return result


def stamp(t):
    return a.as_time(t).isoformat(timespec="milliseconds")


def choose(cloud, google):
    """Use one independent chain, including its own spot, ATM and both sides."""
    if cloud and cloud[1]:
        return "D1"
    if google and google[1]:
        return "Google"
    return "D1" if cloud else "Google" if google else None


def next_quality(rec, identity, point, raw, minute):
    """One mutually exclusive ATM state per scheduled minute for this expiry."""
    if point and point[2] is not None:
        return "paired"
    if rec:
        node = next(n for n in rec["data"] if n["strike_price"] == identity[0])
        call, put = (a.positive(node[k]["option_greeks"].get("iv")) for k in a.SIDES)
        return "callOnly" if call else "putOnly" if put else "neither"
    if raw is None:
        return "missingChain"
    if not valid_clock(raw, minute):
        return "invalidClock"
    return "invalidChain"


def valid_clock(row, minute):
    start, end = row.get("requested_ms"), row.get("received_ms")
    return (type(start) is int and type(end) is int and row.get("minute") == minute
            and minute <= start <= end < minute + a.MIN)


def observation(rec, key):
    row = next(r for r in rec["data"] if r["strike_price"] == key[0])
    sides = [row[s]["option_greeks"].get("iv") for s in a.SIDES]
    at = books.millis(rec.get("chain_retrieved_at") or rec["retrieved_at"])
    return [at, key[0], sum(sides)/2 if all(map(a.positive, sides)) else None]


def sample(sym, day, periods, t, dates, futures, records, reference):
    exchange = "BFO" if sym == "SENSEX" else "NFO"
    windows = [dict(start=a.minute(start), end=a.minute(end)) for start, end in periods]
    w = dict(start=windows[0]["start"], end=windows[-1]["end"], windows=windows)
    spec = dict(option_expiries=dates, futures=[dict(expiry=d, instrument_key=k) for d, k in futures.items()])
    if reference:
        records = [*records, reference]
    result = dict(day=day, provider="Upstox", schema=1, mode="snapshot", records=records,
                  status="complete" if len(records) == len(dates)+1 else "partial",
                  catalogue=dict(day=day, indices={sym: spec}), nfo_session_validated=exchange == "NFO",
                  exchange_session=dict(day=day, start=w["start"], end=w["end"], exchanges={exchange: w}),
                  retrieved_at=stamp(max(books.millis(r["retrieved_at"]) for r in records)))
    if sym in a.GROUPS["secondary"]:
        result["feed"] = "index-pilot"
    return result


def quoted(rec, book):
    """Attach only matching full quotes to the selected chain. Keep its Greek clock."""
    fresh = set(book["fresh_keys"])
    for row in rec["data"]:
        for side in a.SIDES:
            option = row.get(side) or {}
            token = option.get("instrument_key")
            if token not in fresh:
                continue
            quote = book["quotes"][token]
            depth = quote.get("depth") or {}
            bid = (depth.get("buy") or [{}])[0]
            ask = (depth.get("sell") or [{}])[0]
            option.setdefault("market_data", {}).update(
                quote_timestamp=quote["timestamp"], quote_source=books.SOURCE,
                bid_price=bid.get("price"), bid_qty=bid.get("quantity"),
                ask_price=ask.get("price"), ask_qty=ask.get("quantity"))
    rec.setdefault("chain_retrieved_at", rec["retrieved_at"])
    rec["retrieved_at"] = stamp(max(books.millis(rec["retrieved_at"]), book["available_ms"]))


def listing_review(db, sym, day, exported, witnessed):
    """Prior listings may veto silent promotion, never supply today's contracts."""
    result = {"catalogueOmissions": sorted(witnessed.difference(exported)),
              "unconfirmedExpiries": sorted(set(exported).difference(witnessed))}
    since = (a.date.fromisoformat(day) - a.timedelta(days=7)).isoformat()
    try:
        rows = db.read(sym, "SELECT id,data FROM daily WHERE id>=? AND id<? ORDER BY id DESC LIMIT 1",
                       ["listed/"+since, "listed/"+day])
        if not rows:
            result["priorCatalogueUnavailable"] = True
        else:
            prior = json.loads(rows[0]["data"])
            recorded = rows[0]["id"].removeprefix("listed/")
            a.check(since <= recorded < day and prior and prior == sorted(set(prior))
                    and all(a.date.fromisoformat(d).isoformat() == d and d >= recorded for d in prior))
            result["priorCatalogueDay"] = recorded
            result["pendingListingChanges"] = sorted(d for d in prior if d >= day and d not in exported)
    except Exception:
        result["priorCatalogueUnavailable"] = True
    return result


def build(sym, day, periods, until, native, db, archive, root):
    from scripts.close_surface_history import close_observation, front_close_mark
    from scripts.publish_chart_history import captured_iv
    from volatility_lab.storage.unified_history import capture_surface

    slots, cutoff = a.calendar(periods, until)
    slots = sorted(slots)
    # Decode the signed export against exactly its own inventory. Reconcile
    # against independent dated Google evidence, including an omitted front.
    exported = db.catalogue(sym, day)
    a.check(exported)
    session_slots = set(slots)
    witnessed = {exp for t, exp in native if t in session_slots and exp >= day}
    witnessed.update(exp for exp in getattr(native, "spec", {}) if day <= exp)
    review = listing_review(db, sym, day, exported, witnessed)
    dates = sorted(set(exported) | witnessed)
    folder = root / sym
    folder.mkdir(exist_ok=True)
    receipt, manifest = download(day, sym, db, folder)
    a.check(manifest["slots"] == slots)
    raw = db.read(sym, "SELECT data FROM daily WHERE id=?", ["futures/"+day])
    catalogue = json.loads(raw[0]["data"]) if raw else []
    evidence = dict(schema=1, day=day, symbol=sym, primary=receipt, expiries=dates, cutoff=cutoff,
                    contracts=catalogue, originals={}, minutes=[])
    desk = dict(schema=1, day=day, symbol=sym, marks={}, series=[], basis=[])
    if day in dates:
        desk["window"] = dict(start=slots[0], end=slots[-1])
    absent = defaultdict(set)
    counts = defaultdict(int)
    second = defaultdict(lambda: defaultdict(int))
    coverage = defaultdict(lambda: {"states": defaultdict(int), "pairSources": defaultdict(int)})
    gaps = defaultdict(set)
    group = "primary" if sym in a.GROUPS["primary"] else "secondary"
    basis_files = []
    buyer_files = []
    offset = 0
    for file in manifest["files"]:
        times = slots[offset:offset+file["stats"]["expected"]]
        a.check(times and file["name"].startswith(day+"-"+sym+"-"+a.as_time(times[0]).strftime("%H%M")+"-"))
        offset += len(times)
        chunk = unpack((folder/file["name"]).read_bytes(), sym, day, exported, cutoff, times, file)
        for t in times:
            active = [d for d in dates if d > day or t < cutoff]
            a.check(active)
            futures = {d: k for k, kind, d, _ in catalogue if kind == "FUT" and (d > day or t < cutoff)}
            row = chunk[t]
            records, choices, docs = [], {}, {}
            def google(label):
                path = native.paths[t, label]
                if path not in docs:
                    data = path.read_bytes()
                    evidence["originals"][path.name] = sha256(data).hexdigest()
                    docs[path] = include_siblings(a.unzip(data), group, day)
                return next(r for r in docs[path]["records"] if r["label"] == (
                    "quotes" if label == "reference" else sym+"|"+label))
            def book(label, grid):
                if ("book", label) in row:
                    try:
                        result = books.decode(row["book", label], sym, a.KEYS[sym], grid, futures)
                        if result["complete"]:
                            return result
                    except a.BAD:
                        counts["rejectedQuoteGroups"] += 1
                absent["missingBackupQuotes"].add(t)
                return None
            reference = None
            ref = book("reference", {})
            if ref:
                reference = dict(label="quotes", retrieved_at=stamp(ref["available_ms"]), data=ref["quotes"])
                choices["reference"] = "D1"
                counts["recoveredReferences"] += int((t, "reference") not in native.books)
            elif (t, "reference") in native.books and (not futures or native.futures[t] == futures):
                reference = google("reference")
                futures = native.futures[t]
                choices["reference"] = native.paths[t, "reference"].name
            else:
                absent["missingReferenceMinutes"].add(t)
            for i, exp in enumerate(active):
                counts["expectedChains"] += 1
                key = (t, exp)
                orig = native.get(key)
                if not orig:
                    counts["googleMissingChains"] += 1
                    absent["missingGoogleMinutes"].add(t)
                cloud = None
                raw = row.get(("chain", exp))
                if raw:
                    try:
                        cloud = a.validate(raw, sym, True)
                    except a.BAD:
                        counts["rejectedBackupRecords"] += 1
                if not cloud:
                    absent["missingBackupChains"].add(t)
                src = choose(cloud, orig)
                rec = point = identity = None
                if src == "D1":
                    identity = cloud[0]
                    rec = dict(label=sym+"|"+exp, retrieved_at=stamp(raw["received_ms"]), data=raw["chain"])
                    counts["cloudChains"] += 1
                    counts["recoveredChains"] += int(not orig)
                elif src:
                    identity = orig[0]
                    rec = google(exp)
                    counts["googleFallbackChains"] += 1
                else:
                    absent["incompleteChains"].add(t)
                line = {"chain": native.paths[key].name if src == "Google" else src}
                choices[exp] = line
                grid = books.legs(rec["data"]) if rec else {}
                overlay = book(exp, grid)
                if overlay and rec:
                    line["book"] = "D1"
                    counts["recoveredQuoteGroups"] += int(key not in native.books)
                    quoted(rec, overlay)
                elif rec and key in native.books and grid == native.grids.get(key):
                    line["book"] = native.paths[key].name
                    orig_rec = google(exp)
                    if src == "D1":
                        md = {leg["instrument_key"]: leg["market_data"] for r in orig_rec["data"]
                              for s in a.SIDES if (leg := r.get(s)) and leg.get("market_data", {}).get("quote_source") == books.SOURCE}
                        for r in rec["data"]:
                            for side in a.SIDES:
                                leg = r.get(side) or {}
                                old = md.get(leg.get("instrument_key"))
                                if old and books.fresh(old.get("quote_timestamp"), t, books.millis(orig_rec["retrieved_at"]),
                                                       books.millis(orig_rec["retrieved_at"])):
                                    leg["market_data"].update({k: old.get(k) for k in (
                                        "quote_source", "quote_timestamp", "bid_price", "ask_price", "bid_qty", "ask_qty")})
                        rec["chain_retrieved_at"] = rec["retrieved_at"]
                        rec["retrieved_at"] = max(rec["retrieved_at"], stamp(books.millis(orig_rec["retrieved_at"])))
                else:
                    absent["missingOptionBookMinutes"].add(t)
                if rec:
                    records.append(rec)
                    point = observation(rec, identity)
                if i < 2:
                    compact = row.get(("iv", exp))
                    try:
                        a.check(compact and (not raw or cloud))
                        ident, valid = a.validate(compact, sym, False)
                        # Keep Google independent. A retained D1 chain can only
                        # be supplemented by the writer's exact front retry.
                        if raw and (compact["received_ms"], compact["requested_ms"]) != (
                                raw["received_ms"], raw["requested_ms"]):
                            a.check(i == 0 and not cloud[1] and valid and ident == cloud[0]
                                    and books.front_retry(compact, raw["received_ms"]))
                        elif raw:
                            a.check(ident == cloud[0] and valid == cloud[1])
                        if valid and (not point or (point[2] is None and ident == identity
                                                    and compact["requested_ms"] >= point[0])):
                            point = [compact["received_ms"], ident[0], (compact["call_iv"]+compact["put_iv"])/2]
                            line["ivOnly"] = True
                            counts["ivOnlyRecords"] += 1
                    except a.BAD:
                        absent["missingBackupIVReceipts"].add(t)
                state = next_quality(rec, identity, point, raw, t)
                coverage[exp]["states"][state] += 1
                if state == "paired":
                    source = "D1Receipt" if line.get("ivOnly") else src
                    a.check(source in ("D1Receipt", "D1", "Google"))
                    coverage[exp]["pairSources"][source] += 1
                else:
                    gaps[exp].add(t)
                if i == 1:
                    # Already decoded in memory. No extra reads or attempt to pair different ticks.
                    quality = second[exp]
                    quality["expected"] += 1
                    quality[state] += 1
                    if raw is not None and not valid_clock(raw, t):
                        quality["rejectedChainClocks"] += 1
                    if compact is not None and not valid_clock(compact, t):
                        quality["rejectedReceiptClocks"] += 1
                    if line.get("ivOnly"):
                        quality["receiptPairs"] += 1
                    elif src == "Google":
                        quality["googleChains"] += 1
                if i == 0:
                    if not point or point[2] is None:
                        absent["missingFrontIV"].add(t)
                    else:
                        counts["recoveredFrontPairs"] += int(not orig or not orig[1])
                    if point and exp == day:
                        desk["series"].append(point)
            evidence["minutes"].append([t, choices])
            if all(t not in absent[k] for k in ("missingFrontIV", "incompleteChains",
                                                 "missingReferenceMinutes", "missingOptionBookMinutes")):
                counts["completeSnapshotMinutes"] += 1
            if not records:
                continue
            doc = sample(sym, day, periods, t, active, futures, records, reference)
            if day in active and reference:
                listing = doc["catalogue"]["indices"][sym]
                if native.spec.get(day):
                    listing["option_lot_sizes"] = {day: native.spec[day]}
                small = dict(doc, records=[r for r in doc["records"] if r["label"] in ("quotes", sym+"|"+day)])
                dest = folder / f"{t}.json.gz"
                dest.write_bytes(gzip.compress(a.encode(small), compresslevel=1))
                basis_files.append(str(dest))
                # Never combine Google and D1 clocks for the buyer. An IV-only
                # retry also cannot replace the original chain's Greeks.
                selected = choices.get(day, {})
                if (choices.get("reference") == "D1" and selected.get("chain") == "D1"
                        and selected.get("book") == "D1"):
                    buyer_files.append(dest)
            marks = desk["marks"]
            if a.as_time(t).strftime("%H%M") == "1515":
                marks["surface"] = capture_surface(doc, sym)
            if t == slots[-1]:
                origin = a.as_time(t)
                marks["close"] = close_observation(doc, sym, origin)
                marks["eod"] = front_close_mark(doc, sym, origin, marks["close"])
                if group == "primary":
                    marks["latest"] = captured_iv(doc, sym, day+"-"+sym+"-verified")
    a.check(offset == len(slots))
    if basis_files:
        payload = {"files": basis_files, "directory": a.contract_reference.current.get()}
        out = subprocess.run(["node", str(a.ROOT/"scripts/expiry_iv_captures.cjs"), day, group],
                             input=json.dumps(payload), text=True, stdout=subprocess.PIPE, check=True)
        desk["basis"] = [r["basis"][sym] for r in json.loads(out.stdout).values() if sym in r["basis"]]
        if buyer_files and payload["directory"] and payload["directory"]["day"] == day:
            try:
                from scripts import expiry_replay
                grid = sorted({k for s, exp, k, _ in payload["directory"]["ids"].values() if s == sym and exp == day})
                future = next((k for k, kind, d, _ in catalogue if kind == "FUT" and d == day), None)
                desk["buyer"] = expiry_replay.build(buyer_files, sym, day, slots[0], cutoff,
                                                    native.spec.get(day), future, grid)
            except Exception as exc:
                # The existing evidence, exports and recovery must always finish.
                print("::warning::Expiry replay withheld", sym, day, type(exc).__name__)
    counts["frontAvailable"] = len(slots)-len(absent["missingFrontIV"])
    for k in ("googleMissingChains", "recoveredChains", "recoveredFrontPairs", "ivOnlyRecords",
              "recoveredQuoteGroups", "recoveredReferences", "rejectedBackupRecords", "completeSnapshotMinutes",
              "cloudChains", "googleFallbackChains"):
        counts.setdefault(k, 0)
    stats = dict(counts, expectedMinutes=len(slots), **{k: a.ranges(v) for k, v in absent.items()})
    stats["nextByExpiry"] = {exp: dict(q) for exp, q in second.items()}
    stats["atmByExpiry"] = {}
    for exp, data in sorted(coverage.items()):
        states, sources = dict(data["states"]), dict(data["pairSources"])
        expected, paired = sum(states.values()), states.get("paired", 0)
        a.check(sum(sources.values()) == paired and len(gaps[exp]) == expected - paired)
        stats["atmByExpiry"][exp] = dict(expected=expected, states=states, pairSources=sources,
                                          unpairedMinutes=a.ranges(gaps[exp]))
        a.write_summary(f'{sym} · ATM {exp} · paired {paired}/{expected} · '
                        f'D1 {sources.get("D1", 0)} · Google {sources.get("Google", 0)} · '
                        f'receipt {sources.get("D1Receipt", 0)} · gaps {len(gaps[exp])}')
    stats["nextUnavailable"] = sum(q["expected"] - q.get("paired", 0) for q in second.values())
    for exp, q in second.items():
        a.write_summary(f'{sym} · next {exp} · pairs {q.get("paired", 0)}/{q["expected"]} · '
                        f'call only {q.get("callOnly", 0)} · put only {q.get("putOnly", 0)} · '
                        f'neither {q.get("neither", 0)} · absent chain {q.get("missingChain", 0)} · '
                        f'invalid chain {q.get("invalidChain", 0)} · '
                        f'rejected clocks {q.get("rejectedChainClocks", 0) + q.get("rejectedReceiptClocks", 0)}')
    stats.update(review)
    stats["exportBytes"] = sum(f.get("size", 0) for f in [receipt, *manifest["files"]])
    evidence["quality"] = stats.copy()
    stats["verifiedArchive"] = archive.store(day+"-"+sym+"-verified", evidence)
    desk["archive"] = stats["verifiedArchive"]
    stats["primaryPack"] = archive.store(day+"-"+sym+"-desk", desk)
    a.write_summary(f'{sym} · {counts["cloudChains"]} D1 chains · {counts["googleFallbackChains"]} Google fallback · '
                    f'{len(desk["series"])} expiry minutes · {len(desk["basis"])} basis · marks '+
                    ", ".join(k for k, v in desk["marks"].items() if v))
    return stats, desk["marks"]
