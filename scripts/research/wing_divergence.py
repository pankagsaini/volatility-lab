"""Test whether fixed-strike wing repricing adds to ATM IV at 10:00 IST."""
import argparse
from concurrent.futures import ProcessPoolExecutor
from io import BytesIO
from tempfile import NamedTemporaryFile
from collections import Counter
import csv
from datetime import date, datetime, timedelta, timezone
import gzip
from hashlib import sha256
import json
from math import isfinite, log
from pathlib import Path
import re
from zipfile import ZipFile

import numpy as np

STEPS = {"NIFTY": 50, "BANKNIFTY": 100, "SENSEX": 100, "FINNIFTY": 50, "MIDCPNIFTY": 25}
IST = timezone(timedelta(hours=5, minutes=30))
LOCK, SIGNAL, END = 585, 600, 630  # Completed observations at 09:45, 10:00 and 10:30 IST.


def positive(value):
    return type(value) in (float, int) and isfinite(value) and value > 0


def observe(spot, atm, wings, prices, atm_iv):
    """Prices contains the same four contract keys at lock and signal time."""
    if not positive(atm_iv):
        return {"status": "missing signal ATM IV"}
    past, now = prices
    keys = [(atm, "CE"), (atm, "PE"), (wings[0], "CE"), (wings[1], "PE")]
    if any(not positive(marks.get(k)) for marks in prices for k in keys):
        return {"status": "missing fixed-strike marks"}
    changes = [log((now[a] + now[b]) / (past[a] + past[b])) for a, b in (keys[:2], keys[2:])]
    if any(not positive(spot.get(m)) for m in range(SIGNAL, END + 1)):
        return {"status": "incomplete 30-minute spot path"}
    rv = sum(log(spot[t] / spot[t - 1]) ** 2 for t in range(SIGNAL + 1, END + 1))
    return dict(status="usable", atm=atm, call_wing=wings[0], put_wing=wings[1],
                call_wing_log_change=log(now[keys[2]] / past[keys[2]]),
                put_wing_log_change=log(now[keys[3]] / past[keys[3]]),
                wing_minus_body=changes[1] - changes[0], atm_iv_pct=atm_iv, next_30m_rv=rv)


def candle_study(bars, step):
    by_minute = {}
    for minute, spot, quotes in bars:
        if minute in by_minute:
            raise ValueError("Duplicate minute in verified pack")
        by_minute[minute] = (spot, quotes)
    if not all(positive(by_minute.get(t, (None,))[0]) for t in (LOCK, SIGNAL)):
        return {"status": "missing lock or signal spot"}
    # Same rounding policy as Rolling options. No contract is reselected at 10:00.
    atm = int(by_minute[LOCK][0] / step + 0.5) * step
    wings = (atm + 2 * step, atm - 2 * step)
    marks = []
    iv = {}
    for minute in (LOCK, SIGNAL):
        points = {}
        for key, close, sigma in by_minute[minute][1]:
            strike, side = int(key[:-2]), key[-2:]
            if (strike, side) in points or side not in ("CE", "PE"):
                raise ValueError("Duplicate or invalid option in verified pack")
            points[strike, side] = close
            if minute == SIGNAL:
                iv[strike, side] = sigma
        marks.append(points)
    # The baseline is the contemporaneous ATM IV, independent of the locked basket.
    current_atm = int(by_minute[SIGNAL][0] / step + 0.5) * step
    sides = [iv.get((current_atm, side)) for side in ("CE", "PE")]
    atm_iv = sum(sides) / 2 if all(map(positive, sides)) else None
    return observe({m: v[0] for m, v in by_minute.items()}, atm, wings, marks, atm_iv)


def _study_window(job):
    directory, key, ref, step, study, cache, revision = job
    name = ref["name"]
    raw = (directory / name).read_bytes()
    if sha256(raw).hexdigest() != ref["sha256"]:
        raise ValueError(f"Pack checksum mismatch: {name}")
    # Cache only the study's dated observations, never prices as executable fills or final P&L.
    if cache is not None:
        identity = sha256(f"{revision}:{step}:{name}".encode()).hexdigest()
        path = cache / (identity + ".json")
        if path.exists():
            digest, _, payload = path.read_bytes().partition(b"\n")
            if digest == sha256(identity.encode() + payload).hexdigest().encode():
                return json.loads(payload)

    rows = {}
    with ZipFile(BytesIO(raw)) as archive:
        members = archive.namelist()
        if len(members) != len(set(members)):
            raise ValueError(f"Duplicate day in {name}")
        for member in members:
            if not re.fullmatch(r"\d{4}-\d{2}-\d{2}\.json\.gz", member):
                raise ValueError(f"Invalid day member: {member}")
            day = member[:10]
            if not key.split("_")[1] <= day < key.split("_")[2][:10]:
                raise ValueError(f"Day outside window: {member}")
            rows[day] = study(json.loads(gzip.decompress(archive.read(member))), step)
    if cache is not None:
        payload = json.dumps(rows, allow_nan=False, separators=(",", ":")).encode()
        digest = sha256(identity.encode() + payload).hexdigest().encode()
        with NamedTemporaryFile(dir=cache, delete=False) as f:
            f.write(digest + b"\n" + payload)
        Path(f.name).replace(path)
    return rows


def dhan_rows(directory, *, study=candle_study, requested_cycle=None, workers=1, cache=None):
    catalogue = json.loads((directory / "catalog.json").read_bytes())
    if catalogue["schema"] != 1:
        raise ValueError("Unknown rolling catalogue")
    if workers < 1:
        raise ValueError("workers must be positive")
    jobs = []
    revision = None
    if cache is not None:
        # Both built-in studies depend on this reader and their defining module.
        if study is not candle_study and (Path(study.__code__.co_filename).resolve() != Path(__file__).with_name("paired_exits.py").resolve()
                                          or study.__name__ != "simulate"):
            raise ValueError("Caching requires a built-in pack study")
        cache.mkdir(exist_ok=True, parents=True)
        revision = sha256(Path(__file__).read_bytes() + Path(study.__code__.co_filename).read_bytes()
                          + study.__name__.encode()).hexdigest()
    sessions = {}
    for key, item in sorted(catalogue["windows"].items()):
        symbol = item["symbol"]
        cycle = requested_cycle or ("WEEK" if symbol in ("NIFTY", "SENSEX") else "MONTH")
        if requested_cycle and cycle not in item["cycles"]:
            continue
        ref = item["cycles"][cycle]
        name = ref["name"]
        if (not re.fullmatch(rf"{symbol}_(\d{{4}}-\d{{2}}-\d{{2}})_(\d{{4}}-\d{{2}}-\d{{2}})\.zip", key)
                or item["name"] != key or not re.fullmatch("[0-9a-f]{64}", ref["sha256"])
                or name != f"{key[:-4]}_{cycle}_{ref['sha256']}.zip"):
            raise ValueError("Invalid rolling catalogue identity")
        jobs.append((directory, key, ref, STEPS[symbol], study, cache, revision))

    def collect(results):
        for job, rows in zip(jobs, results, strict=True):
            symbol = catalogue["windows"][job[1]]["symbol"]
            for day, row in rows.items():
                session = symbol, day
                if session in sessions and sessions[session] != row:
                    sessions[session] = {"status": "conflicting published day"}
                else:
                    sessions[session] = row

    if workers == 1:
        collect(map(_study_window, jobs))
    else:
        with ProcessPoolExecutor(max_workers=workers) as pool:
            collect(pool.map(_study_window, jobs))
    for symbol in STEPS:
        # Independently recorded spot closes identify sessions with no option pack.
        days = sorted(d for s, d in sessions if s == symbol)
        if days:
            for day in catalogue.get("closes", {}).get(symbol, {}):
                if days[0] <= day <= days[-1]:
                    sessions.setdefault((symbol, day), {"status": "missing option day"})
    return [dict(symbol=s, day=d, **v) for (s, d), v in sorted(sessions.items())]


def nearest_wing(chain, atm, side):
    index = 3 if side == "CE" else 8
    direction = 1 if side == "CE" else -1
    candidates = [(direction * c[index], c[0]) for c in chain
                  if direction * (c[0] - atm) > 0 and type(c[index]) in (float, int)
                  and 0 < direction * c[index] < 1]
    if not candidates or not min(candidates)[0] <= 0.20 <= max(candidates)[0]:
        return None
    return min(candidates, key=lambda x: (abs(x[0] - .20), abs(x[1] - atm), x[1]))[1]


def book_mids(point, keys, lot):
    at = datetime.fromisoformat(point["at"]).timestamp() * 1000
    times, mids = [], {}
    for strike, side in keys:
        pair = point.get("quoteEvidence", {}).get(f"{strike:g}") or []
        idx = 0 if side == "CE" else 1
        book = pair[idx] if len(pair) > idx else None
        if not book or len(book) != 6:
            return {}
        _, stamp, bid, ask, bid_size, ask_size = book
        if (not all(map(positive, (stamp, bid, ask, bid_size, ask_size)))
                or bid >= ask or min(bid_size, ask_size) < lot or not 0 <= at - stamp <= 60_000):
            return {}
        times.append(stamp)
        mids[strike, side] = (bid + ask) / 2
    return mids if max(times) - min(times) <= 5000 else {}


def recorded_study(session):
    points = {}
    day = session["date"]
    for point in session["points"]:
        stamp = datetime.fromisoformat(point["at"])
        if stamp.utcoffset() is None or str(stamp.astimezone(IST).date()) != day:
            raise ValueError("Invalid capture time")
        local = stamp.astimezone(IST)
        minute = local.hour * 60 + local.minute + bool(local.second or local.microsecond)
        if minute not in points or stamp > points[minute][0]:
            points[minute] = stamp, point
    if LOCK not in points or SIGNAL not in points:
        return {"status": "missing lock or signal capture"}
    start, end = points[LOCK][1], points[SIGNAL][1]
    atm, signal_atm = start.get("atm"), end.get("atm")
    if not all(map(positive, (atm, signal_atm, session.get("lot")))):
        return {"status": "missing ATM or dated lot"}
    wings = tuple(nearest_wing(start["chain"], atm, side) for side in ("CE", "PE"))
    if None in wings:
        return {"status": "20-delta wing outside captured chain"}
    keys = [(atm, "CE"), (atm, "PE"), (wings[0], "CE"), (wings[1], "PE")]
    marks = [book_mids(p, keys, session["lot"]) for p in (start, end)]
    if not all(marks):
        return {"status": "missing synchronized one-lot books"}
    center = next((r for r in end["chain"] if r[0] == signal_atm), None)
    iv = (center[2] + center[7]) / 2 if center and all(map(positive, (center[2], center[7]))) else None
    return observe({t: p[1].get("spot") for t, p in points.items()}, atm, wings, marks, iv)


def recorded_rows(directory):
    manifest = json.loads((directory / "manifest.json").read_bytes())
    rows = []
    seen = set()
    for item in manifest["sessions"]:
        symbol, day = item["symbol"], item["date"]
        if item.get("source", "").startswith("Dhan"):
            continue
        name = f"{symbol}-{day}.json"
        if symbol not in STEPS or item["file"] != name or (symbol, day) in seen:
            raise ValueError("Invalid replay catalogue identity")
        seen.add((symbol, day))
        raw = (directory / name).read_bytes()
        if sha256(raw).hexdigest() != item["sha256"]:
            raise ValueError(f"Replay checksum mismatch: {name}")
        session = json.loads(raw)
        if (session["symbol"], session["date"]) != (symbol, day):
            raise ValueError(f"Invalid replay session: {name}")
        chains = [session, *session.get("otherExpiries", {}).values()]
        chain = min((c for c in chains if c["expiry"] >= day), key=lambda c: c["expiry"], default=None)
        result = recorded_study(chain) if chain else {"status": "missing front expiry"}
        rows.append(dict(symbol=symbol, day=day, expiry=chain["expiry"] if chain else "", **result))
    return rows


def design(rows, sign_only=False):
    return np.asarray([[1, (r["atm_iv_pct"] / 100) ** 2,
                        float(r["wing_minus_body"] > 0) if sign_only else r["wing_minus_body"]] for r in rows])


def error_differences(train, test, sign_only=False):
    x, z = design(train, sign_only), design(test, sign_only)
    if np.linalg.matrix_rank(x) < 3:
        return None
    y = np.array([r["next_30m_rv"] for r in train])
    target = np.array([r["next_30m_rv"] for r in test])
    errors = []
    for cols in (2, 3):
        coef = np.linalg.lstsq(x[:, :cols], y, rcond=None)[0]
        forecast = np.maximum(0, z[:, :cols] @ coef)
        errors.append(np.abs(forecast - target))
    return errors


def paired_summary(tests):
    """Resample complete calendar weeks; positive gain means a lower forecast error."""
    if not tests:
        return None
    diffs = np.asarray([base - wing for _, base, wing in tests])
    weeks = [date.fromisoformat(day).isocalendar()[:2] for day, _, _ in tests]
    groups = {}
    for key, diff in zip(weeks, diffs):
        groups.setdefault(key, []).append(diff)
    totals = np.asarray([sum(g) for g in groups.values()])
    sizes = np.asarray([len(g) for g in groups.values()])
    report = {"sessions": len(tests), "weeks": len(groups), "baseline_mae": float(np.mean([v[1] for v in tests])),
              "with_wings_mae": float(np.mean([v[2] for v in tests])), "mae_reduction": float(diffs.mean())}
    if len(groups) >= 20:
        draws = np.random.default_rng(20261210).integers(len(groups), size=(2000, len(groups)))
        means = totals[draws].sum(axis=1) / sizes[draws].sum(axis=1)
        report["weekly_bootstrap_95pct"] = np.percentile(means, [2.5, 97.5]).tolist()
    return report


def summarize(rows):
    """Train through November only; exclude the December 2026 fragment from evaluation."""
    result = {}
    for symbol in STEPS:
        all_days = [r for r in rows if r["symbol"] == symbol]
        usable = [r for r in all_days if r["status"] == "usable"]
        report = {"coverage": dict(Counter(r["status"] for r in all_days)), "test_years": {}}
        result[symbol] = report
        predictions, signs = [], []
        for year in (2024, 2025, 2026):
            cutoff, until = f"{year-1}-12-01", f"{year}-12-01"
            training = [r for r in usable if r["day"] < cutoff]
            test = [r for r in usable if cutoff <= r["day"] < until]
            if len(training) < 252 or not test or (date.fromisoformat(cutoff) -
                    date.fromisoformat(min(r["day"] for r in training))) < timedelta(days=700):
                continue
            errors = error_differences(training, test)
            if errors is None:
                continue
            baseline, wings = errors
            binary = error_differences(training, test, sign_only=True)
            if binary is not None:
                signs.extend((r["day"], a, b) for r, a, b in zip(test, *binary))
            predictions.extend((r["day"], a, b) for r, a, b in zip(test, baseline, wings))
            report["test_years"][year] = {"training_sessions": len(training), "test_sessions": len(test),
                                          "atm_iv_mae": float(baseline.mean()), "atm_iv_plus_wings_mae": float(wings.mean())}
        report["out_of_sample"] = paired_summary(predictions)
        report["positive_divergence_only"] = paired_summary(signs)
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sources = parser.add_mutually_exclusive_group(required=True)
    sources.add_argument("--packs", type=Path, help="Verified rolling Drive directory with catalog.json")
    sources.add_argument("--replay", type=Path, help="Local capture replay directory with manifest.json and session files")
    parser.add_argument("--sessions", type=Path, help="Optional output CSV of observations and exclusions")
    parser.add_argument("--workers", type=int, default=1, help="Local pack reader processes")
    parser.add_argument("--cache", type=Path, help="Private local directory for checksummed study results")
    args = parser.parse_args()
    rows = dhan_rows(args.packs, workers=args.workers, cache=args.cache) if args.packs else recorded_rows(args.replay)
    if args.sessions:
        fields = dict.fromkeys(["symbol", "day", "status", *(k for r in rows for k in r)])
        with args.sessions.open("w", encoding="utf-8", newline="") as out:
            writer = csv.DictWriter(out, fieldnames=fields)
            writer.writeheader()
            writer.writerows(rows)
    method = "Dhan traded closes, two strike steps" if args.packs else "Upstox one-lot book midpoints, nearest bracketed 20 delta"
    print(json.dumps({"method": method, "indices": summarize(rows)}, indent=2, allow_nan=False))


if __name__ == "__main__":
    main()
