"""Verify VL1 members offline. Supply an independent receipt to authenticate the manifest."""
import argparse
from datetime import date, datetime, timedelta, timezone
import gzip
from hashlib import sha256
from io import BytesIO
import json
from pathlib import Path
import re

if __package__:
    from . import snapshot_books as books
    from .retention_proof import key_proof
else:
    import snapshot_books as books
    from retention_proof import key_proof

IST = timezone(timedelta(hours=5, minutes=30))
KEYS = {"NIFTY": "NSE_INDEX|Nifty 50", "BANKNIFTY": "NSE_INDEX|Nifty Bank",
        "SENSEX": "BSE_INDEX|SENSEX", "FINNIFTY": "NSE_INDEX|Nifty Fin Service",
        "MIDCPNIFTY": "NSE_INDEX|NIFTY MID SELECT"}


def require(ok):
    if not ok:
        raise ValueError("Inconsistent archive")


def clock(t):
    return datetime.fromtimestamp(t / 1000, IST).strftime("%H%M")


def checked(root, name, digest):
    require(re.fullmatch(r"[A-Za-z0-9_.-]{1,160}", name) and re.fullmatch(r"[a-f0-9]{64}", digest))
    path = root / name
    require(not path.is_symlink() and path.stat().st_size <= 5_000_000)
    raw = path.read_bytes()
    require(sha256(raw).hexdigest() == digest)
    return raw


def read_member(raw):
    with gzip.GzipFile(fileobj=BytesIO(raw)) as stream:
        data = stream.read(40_000_001)
    require(len(data) <= 40_000_000)
    return json.loads(data)


def validate_grid(symbol, expiry, rows):
    require(isinstance(rows, list) and rows)
    strikes = set()
    for row in rows:
        k = row["strike_price"]
        require(row["expiry"] == expiry and row["underlying_key"] == KEYS[symbol]
                and books.positive(k) and k not in strikes and books.positive(row["underlying_spot_price"])
                and row["underlying_spot_price"] == rows[0]["underlying_spot_price"])
        strikes.add(k)
    grid = books.legs(rows)
    prefix = "BSE_FO|" if symbol == "SENSEX" else "NSE_FO|"
    require(grid and len(set(grid.values())) == len(grid)
            and all(key.startswith(prefix) and len(key) > len(prefix) for key in grid.values()))
    return grid


def validate_iv(row, grid, prefix):
    k, spot = row["atm"], row["spot"]
    require(books.positive(k) and books.positive(spot))
    c, p = row["call_key"], row["put_key"]
    require(c != p and all(key.startswith(prefix) and len(key) > len(prefix) for key in (c, p)))
    if grid is not None:
        require(grid.get((k, "CE")) == c and grid.get((k, "PE")) == p)
    strikes = json.loads(row["strikes"]) if isinstance(row["strikes"], str) else row["strikes"]
    require(0 < len(strikes) <= 41)
    previous = 0
    for strike, call, put in strikes:
        require(books.positive(strike) and strike > previous
                and all(x is None or books.positive(x) for x in (call, put)))
        previous = strike
    require(strikes[0][0] <= spot <= strikes[-1][0])
    center = min(strikes, key=lambda r: (abs(r[0]-spot), r[0]))
    if k != spot:
        hi = next(i for i, mark in enumerate(strikes) if mark[0] > spot)
        require(strikes[hi][0] - strikes[hi-1][0] == min(b[0]-a[0] for a, b in zip(strikes, strikes[1:])))
    require(center == [k, row["call_iv"], row["put_iv"]])
    return all(books.positive(x) for x in center[1:])


def match_capture(row, meta, rows, paired, front):
    """Match actual broker sides. A fresh front retry intentionally has a different clock."""
    spot = rows[0]["underlying_spot_price"]
    ordered = sorted(rows, key=lambda r: r["strike_price"])
    pos = min(range(len(rows)), key=lambda i: abs(ordered[i]["strike_price"] - spot))
    require(ordered[pos]["strike_price"] == row["atm"])

    def iv(leg):
        value = (leg.get("option_greeks") or {}).get("iv")
        return value if books.positive(value) else None

    def point(record):
        call, put = record.get("call_options") or {}, record.get("put_options") or {}
        if not (call.get("instrument_key") and put.get("instrument_key")):
            return [record["strike_price"], None, None]
        return [record["strike_price"], iv(call), iv(put)]

    if (row["requested_ms"], row["received_ms"]) == (meta["requested_ms"], meta["received_ms"]):
        saved = json.loads(row["strikes"]) if isinstance(row["strikes"], str) else row["strikes"]
        require(spot == row["spot"] and saved == [point(r) for r in ordered[max(0, pos-20):pos+21]])
        return "same_capture"
    # capture.mjs can retry only a missing front side. The second full chain is not retained.
    # Match the retry floor, post-response delay and strict time budget in capture.mjs.
    start = row["requested_ms"]
    require(front and paired and None in point(ordered[pos])[1:]
            and start >= max(row["minute"] + 12000, meta["received_ms"] + 1200)
            and start + 9000 < row["minute"] + 60000)
    return "retry"


def inspect_chunk(chunk, payload, depth, evidence):
    symbol, day = chunk["symbol"], chunk["day"]
    dates, times, cutoff = chunk["dates"], chunk["times"], chunk["cutoff"]
    require(dates and dates == sorted(set(dates)) and dates[0] >= day and
            all(date.fromisoformat(d).isoformat() == d for d in dates))
    active = {t: [d for d in dates if d > day or t < cutoff] for t in times}
    require(all(active.values()))
    for r in chunk["iv"] + chunk["entries"]:
        require(r["symbol"] == symbol and r["minute"] in active and
                r["minute"] <= r["requested_ms"] <= r["received_ms"] < r["minute"] + 60000)

    grids, groups, iv, captures = {}, {}, {}, {}
    offset = 0
    for e in chunk["entries"]:
        t = e["minute"]
        require(e["offset"] == offset and 0 < e["size"] <= len(payload)-offset)
        raw = payload[offset:offset+e["size"]]
        offset += e["size"]
        if e["kind"] == "chain":
            label = e["expiry"]
            require(label in active[t] and (t, label) not in grids)
            rows = read_member(raw)
            grids[t, label] = validate_grid(symbol, label, rows)
            captures[t, label] = e, rows
        else:
            label = e["label"]
            require(e["kind"] == "book" and (t, label) not in groups and label in [*active[t], "reference"])
            groups[t, label] = e, raw
    require(offset == len(payload))
    prefix = "BSE_FO|" if symbol == "SENSEX" else "NSE_FO|"
    for r in chunk["iv"]:
        key = r["minute"], r["expiry"]
        require(r["expiry"] in active[r["minute"]] and key not in iv)
        iv[key] = validate_iv(r, grids.get(key), prefix)
        front = r["expiry"] == active[r["minute"]][0]
        origin = match_capture(r, *captures[key], iv[key], front) if key in captures else "unlinked"
        if front and iv[key]:
            evidence[origin] += 1

    for (t, label), (meta, raw) in groups.items():
        contracts = read_member(raw)["contracts"]
        futures = {exp: token for token, kind, exp, _ in contracts if kind == "FUT"}
        require(all(token.startswith(prefix) and exp >= day for exp, token in futures.items()))
        # A saved book can outlive a missing chain. Count that linkage gap explicitly.
        grid = grids.get((t, label))
        if label != "reference" and grid is None:
            depth["unlinked_groups"] += 1
            grid = {(k, kind): token for token, kind, exp, k in contracts}
            require(all(token.startswith(prefix) for token in grid.values()))
        decoded = books.decode(dict(meta, body=raw.hex()), symbol, KEYS[symbol], grid, futures)
        if label != "reference":
            for field in ("expected", "received", "fresh", "usable"):
                depth[field] += decoded[field]
            depth["complete_groups"] += int(decoded["complete"])

    stats = dict(expected=len(times), chains=0, books=0, front=0, full=0, missing=[])
    for t in times:
        paired = iv.get((t, active[t][0]), False)
        chains = all((t, d) in grids for d in active[t])
        saved = all((t, d) in groups for d in [*active[t], "reference"])
        stats["front"] += paired
        stats["chains"] += chains
        stats["books"] += saved
        if paired and chains and saved:
            stats["full"] += 1
        else:
            stats["missing"].append([clock(t), not paired, not chains, not saved])
    require(stats == chunk["stats"])
    return stats


def _verify(path, expected_sha256):
    digest = path.stem.split("-")[-1]
    require(expected_sha256 is None or digest == expected_sha256)
    manifest = json.loads(checked(path.parent, path.name, digest))
    symbol, day, slots = manifest["symbol"], manifest["day"], manifest["slots"]
    require(manifest["source"] == "Upstox via Cloudflare" and symbol in KEYS)
    prefix = f"{day}-{symbol}-"
    require(path.name == prefix + "manifest-" + digest + ".json")
    require(slots and slots == sorted(set(slots)) and len(slots) <= 1440)
    require(all(type(t) is int and t % 60000 == 0 and
                datetime.fromtimestamp(t / 1000, IST).date().isoformat() == day for t in slots))
    cutoff = slots[-1]
    if clock(slots[0]) == "0915":
        cutoff = min(cutoff, int(datetime.fromisoformat(day+"T15:30:00+05:30").timestamp()*1000))
    times = []
    count = paired = full = 0
    evidence = dict(same_capture=0, retry=0, unlinked=0)
    catalogue = None
    depth = dict(expected=0, received=0, fresh=0, usable=0, complete_groups=0, unlinked_groups=0)
    for receipt in manifest["files"]:
        data = checked(path.parent, receipt["name"], receipt["hash"])
        require(len(data) == receipt["size"])
        header, payload = data.split(b"\n", 1)
        chunk = json.loads(header)
        require(chunk["schema"] == 1 and chunk["symbol"] == symbol and chunk["day"] == day
                and chunk["stats"] == receipt["stats"] and chunk["cutoff"] == cutoff
                and chunk["broker"] == "Upstox" and chunk["via"] == "Cloudflare")
        require(chunk["times"] and receipt["name"] ==
                prefix + clock(chunk["times"][0]) + "-" + receipt["hash"] + ".vl1")
        if catalogue is None:
            catalogue = chunk["dates"]
        require(catalogue == chunk["dates"])
        times.extend(chunk["times"])
        require(times == slots[:len(times)])
        stats = inspect_chunk(chunk, payload, depth, evidence)
        if "k2" in receipt:
            require(receipt["k2"] == key_proof(chunk["times"], cutoff, catalogue, stats))
        count += len(chunk["entries"])
        paired += stats["front"]
        full += stats["full"]
    require(times == slots)
    return dict(symbol=symbol, day=day, slots=len(times), members=count, paired=paired, full=full,
                option_depth=depth, front_evidence=evidence, receipt_matched=expected_sha256 is not None)


def verify(path, expected_sha256=None):
    try:
        return _verify(path, expected_sha256)
    except (*books.ERRORS, StopIteration) as error:
        raise ValueError("Inconsistent archive") from error


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("manifest", type=Path)
    parser.add_argument("--expected-sha256", help="SHA-256 from an independent, trusted export receipt")
    args = parser.parse_args()
    print(json.dumps(verify(args.manifest, args.expected_sha256)))
