"""Measure historical selector reach against contemporaneous reported Upstox greeks."""

import argparse
from collections import defaultdict
from datetime import datetime
import gzip
import json
from pathlib import Path
from statistics import mean, median, quantiles

from broker_history_store import IST, load_archive_json, SYMBOLS, calendar_records, stamp_us, valid_number


def positive(value):
    n = valid_number(value)
    return n if n is not None and n > 0 else None


def interpolate(points):
    grouped = defaultdict(list)
    for delta, iv in points:
        if delta is not None and 0 <= delta <= 1 and iv is not None:
            grouped[delta].append(iv)
    if .25 in grouped:
        return mean(grouped[.25])
    lower = max((d for d in grouped if d < .25), default=None)
    upper = min((d for d in grouped if d > .25), default=None)
    if lower is None or upper is None:
        return None
    weight = (.25 - lower) / (upper - lower)
    return (1 - weight) * mean(grouped[lower]) + weight * mean(grouped[upper])


def wings(chain, symbol, expiry, cap):
    step = 50 if symbol == "NIFTY" else 100
    legs, spots = {}, set()
    for row in chain:
        strike = positive(row.get("strike_price"))
        if row.get("underlying_key") != SYMBOLS[symbol] or row.get("expiry") != expiry or not strike:
            continue
        spot = positive(row.get("underlying_spot_price"))
        if spot:
            spots.add(spot)
        for side, key, sign in (("CE", "call_options", 1), ("PE", "put_options", -1)):
            leg = row.get(key) or {}
            if not str(leg.get("instrument_key", "")).startswith("NSE_FO|"):
                continue
            greek = leg.get("option_greeks") or {}
            delta = valid_number(greek.get("delta"))
            if (strike, side) in legs:
                return {}
            legs[strike, side] = (delta * sign if delta is not None else None, positive(greek.get("iv")))
    if len(spots) != 1 or not legs:
        return {}
    spot = spots.pop()
    # Use the observed strike grid. The adapter withholds ambiguous ATM ties.
    atm = min((strike for strike, _ in legs), key=lambda k: (abs(k - spot), k))
    if atm % step or abs(atm - spot) >= step / 2 - 1e-8:
        return {}

    def leg_iv(strike, side):
        return legs.get((strike, side), (None, None))[1]

    call, put = leg_iv(atm, "CE"), leg_iv(atm, "PE")
    if not (call and put):
        return {}
    result = {"atm": (call + put) / 2}
    for name, width in (("full", None), ("capped", cap)):
        delta_wings = [interpolate([point for (strike, kind), point in legs.items()
                                    if kind == side and (width is None or
                                       (strike % step == 0 and abs(strike - atm) <= width * step))])
                       for side in ("PE", "CE")]
        if None not in delta_wings:
            result[name] = delta_wings[0] - delta_wings[1]
            result[name + "_bf"] = mean(delta_wings) - result["atm"]
    for k in (2, 3, 5):
        p, c = leg_iv(atm - k * step, "PE"), leg_iv(atm + k * step, "CE")
        if k <= cap and p and c:
            result[f"k{k}"] = p - c
            result[f"k{k}_bf"] = (p + c) / 2 - result["atm"]
    return result


def summarize(rows):
    levels = [v["atm"] for _, _, v in rows if "atm" in v]
    if len(levels) < 2:
        return {"minutes": len(rows), "valid_atm": len(levels)}
    q1, _, q3 = quantiles(levels, n=4, method="inclusive")
    report = {}
    for band, include in (("all", lambda v: True), ("lower_quartile", lambda v: v.get("atm", float("inf")) <= q1),
                          ("upper_quartile", lambda v: v.get("atm", float("-inf")) >= q3)):
        count = defaultdict(int)
        changes = defaultdict(list)
        last = None
        for minute, expiry, v in sorted(rows, key=lambda row: row[:2]):
            if include(v):
                count["minutes"] += 1
                for metric, value in v.items():
                    count[metric] += 1
                    if last and last[0] + 1 == minute and last[1] == expiry and include(last[2]) and metric in last[2]:
                        changes[metric].append(abs(value - last[2][metric]))
            last = minute, expiry, v
        report[band] = {"counts": dict(count), "median_abs_minute_change_pp": {m: median(z) for m, z in changes.items()},
                        "change_pairs": {m: len(z) for m, z in changes.items()}}
    return {"atm_quartiles_pp": [q1, q3], **report}


def audit(directory, start, end):
    latest = {}
    for path in sorted(directory.glob("*_snapshot_*.json.gz")):
        day, _, clock, *_ = path.stem.split("_")
        if not (start <= day <= end and clock[2:4] in {"00", "01", "02", "03", "04", "15", "16", "17", "18", "19"}):
            continue
        obj = load_archive_json(gzip.decompress(path.read_bytes()))
        if obj.get("day") != day or obj.get("status") not in ("complete", "partial"):
            continue
        scopes = defaultdict(list)
        for symbol, _, cycle, rank, expiry in calendar_records(obj):
            scopes[symbol + "|" + expiry].append((symbol, cycle, rank))
        for rec in obj.get("records", []):
            if rec["label"] not in scopes or not isinstance(rec.get("data"), list):
                continue
            received = stamp_us(rec["retrieved_at"])
            observed = stamp_us(rec.get("chain_retrieved_at") or rec["retrieved_at"])
            session = datetime.fromtimestamp(observed / 1e6, IST)
            if observed > received or session.date().isoformat() != day or not "09:15" <= session.strftime("%H:%M") <= "15:29":
                continue
            minute = observed // 60_000_000
            expiry = rec["label"].split("|")[1]
            for scope in scopes[rec["label"]]:
                key = scope, minute
                if key not in latest or (observed, received) > latest[key][:2]:
                    values = wings(rec["data"], scope[0], expiry, 10 if scope[2] == 1 else 3)
                    latest[key] = observed, received, expiry, values
    grouped = defaultdict(list)
    for (scope, minute), (_, _, expiry, values) in latest.items():
        grouped["/".join(map(str, scope))].append((minute, expiry, values))
    return {key: summarize(rows) for key, rows in sorted(grouped.items())}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--captures", type=Path, required=True)
    parser.add_argument("--start", required=True)
    parser.add_argument("--end", required=True)
    args = parser.parse_args()
    print(json.dumps(audit(args.captures, args.start, args.end), indent=2, allow_nan=False))
