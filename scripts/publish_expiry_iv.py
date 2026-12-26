"""Publish captured expiry IV, same-expiry forward inputs and official post-session settlement."""
import argparse
from datetime import date, datetime
from hashlib import sha256
import json
from math import isfinite
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
from zipfile import BadZipFile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from scripts import contract_reference  # noqa: E402
from scripts.exchange_bhavcopy import SYMBOLS, exchange_file  # noqa: E402
from scripts.public_artifact import fetch_json  # noqa: E402
from scripts.refresh_pricing_inputs import rate_check_time  # noqa: E402
from scripts.replay_capture_source import fetch_captures, session_sources  # noqa: E402
from volatility_lab.core.market_calendar import IST  # noqa: E402


def save(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_suffix(".tmp")
    temp.write_text(json.dumps(value, allow_nan=False, separators=(",", ":")), encoding="utf-8")
    temp.replace(path)


def official_settlements(day, windows, cache):
    # Use first observed availability for identical bytes. Receipts survive a later exchange outage.
    path = cache / f"{day}-settlements.json"
    saved = json.loads(path.read_bytes()) if path.is_file() else {}
    for exchange, symbols in SYMBOLS.items():
        due = sorted(s for s in windows.keys() & symbols if datetime.now(IST).timestamp()*1000 >= windows[s]["end"])
        if not due:
            continue
        try:
            source, digest, rows = exchange_file(exchange, date.fromisoformat(day))
        except (OSError, ValueError, KeyError, BadZipFile) as exc:
            print(exchange, day, "settlement file unavailable:", type(exc).__name__)
            continue
        observed_at = datetime.now(IST).isoformat()
        for symbol in due:
            expiring = [r for r in rows if r.get("TckrSymb") == symbol and r.get("FininstrmActlXpryDt") == day and
                        r.get("FinInstrmTp") == "IDO"]
            # The official expiring index-option rows must agree on the underlying settlement level.
            # Daily settlement for an unexpired future and the UndrlygPric column are different fields.
            try:
                prices = {float(r["SttlmPric"]) for r in expiring}
                strikes = {float(r["StrkPric"]) for r in expiring}
            except (KeyError, TypeError, ValueError):
                prices, strikes = set(), set()
            if (len(prices) != 1 or not all(isfinite(v) and v > 0 for v in prices) or
                    {r.get("OptnTp") for r in expiring} != {"CE", "PE"} or len(strikes) < 2 or
                    not all(isfinite(k) and k > 0 for k in strikes)):
                saved.pop(symbol, None)
                continue
            if saved.get(symbol, {}).get("sha256") != digest:
                saved[symbol] = dict(symbol=symbol, expiry=day, source=source, sha256=digest, price=prices.pop(),
                                     field="SttlmPric", observed_at=observed_at)
    save(path, saved)
    return {s: saved[s] for s in windows if s in saved}


def parity_rates(day, observations, cache):
    """Retain only RBI observations usable by a weekly synthetic forward at its own timestamp."""
    times = [q[1] for series in observations.values() for q in series if q[3] == "parity"]
    if not times:
        return []
    path = cache / f"{day}-rates.json"
    candidates = json.loads(path.read_bytes()) if path.is_file() else []
    for name, size in (("pricing-inputs.json", 65536), ("eod-chains.json", 4000000)):
        try:
            bundle = fetch_json(name, size)
            if isinstance(bundle, dict) and bundle.get("schema") == 1:
                rows = [bundle.get("rate")] if name == "pricing-inputs.json" else bundle.get("rate_observations")
                if isinstance(rows, list):
                    candidates.extend(rows)
        except (OSError, RuntimeError, ValueError) as exc:
            print(day, name, "rate publication unavailable:", type(exc).__name__)
    rates = {}
    for row in candidates:
        try:
            checked = rate_check_time(row).timestamp() * 1000
        except (ValueError, TypeError, OverflowError):
            continue
        if any(checked <= at <= checked + 7 * 86400000 for at in times):
            rates[checked] = {k: row[k] for k in ("source", "checked_at", "sha256", "yield_percent", "model_rate")}
    result = [rates[t] for t in sorted(rates)]
    save(path, result)
    return result


def publish(group, reader, day, cache, output, settlement_reader=official_settlements, recovery=None):
    from scripts.primary_publication import expiry
    chosen = expiry(group, day, recovery)
    if chosen is not None:
        windows, series, observations = chosen
        settlements = settlement_reader(day, windows, cache) if windows else {}
        save(output / f"{day}-{group}.json", {"schema": 1, "day": day, "series": series, "windows": windows,
                                             "basis": observations, "settlements": settlements,
                                             "rates": parity_rates(day, observations, cache)})
        print(day, group, "verified primary", {s: len(v) for s, v in series.items()}, flush=True)
        return
    files = reader.inventory(day, day).get(day, [])
    if group == "primary":
        files = [f for f in files if f["name"].endswith("_complete.json.gz")]
    if not files:
        print(group, day, "no captures yet")
        return
    # The verified Cloudflare pack above already passed dated reconciliation.
    # For the independent Google fallback, bind each first write and each
    # checkpoint reuse to the exact expiry listing from the existing build.
    reference = contract_reference.cached_directory(os.getenv("VL_CONTRACT_REFERENCE"), day)
    if not reference and day >= contract_reference.DIRECTORY_START:
        raise ValueError("Dated option directory unavailable. Keep the last published expiry observations.")
    expiry_only = reference and dict(day=day, ids={k: v for k, v in reference["ids"].items() if v[1] == day})
    # Pre-migration sessions without a listing keep the old cache signature.
    listing = None
    if expiry_only:
        listing = sha256(json.dumps(expiry_only, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
    checkpoint = cache / f"{day}-{group}.json"
    saved = json.loads(checkpoint.read_bytes()) if checkpoint.exists() else {}
    known = {f["name"]: saved[f["name"]] for f in files
             if f["name"] in saved and "basis" in saved[f["name"]]
             and saved[f["name"]].get("listing") == listing and saved[f["name"]]["digest"] == f["md5Checksum"]}

    def scan(batch):
        pending = [f for f in batch if f["name"] not in known]
        if not pending:
            return
        with TemporaryDirectory() as raw:
            paths = fetch_captures(reader, day, raw, pending)
            result = subprocess.run(["node", str(ROOT / "scripts/expiry_iv_captures.cjs"), day, group],
                                    input=json.dumps({"files": [str(p) for p in paths], "directory": expiry_only}), text=True,
                                    stdout=subprocess.PIPE, check=True)
        extracted = json.loads(result.stdout)
        for f in pending:
            known[f["name"]] = dict(extracted[f["name"]], digest=f["md5Checksum"], listing=listing)

    # A dated listing on both ends avoids downloading thousands of non-expiry chains.
    for f in (files[0], files[-1]):
        scan([f])
    points, basis, windows, identities = {}, {}, {}, {}
    if not (known[files[0]["name"]]["outsideExpiry"] and known[files[-1]["name"]]["outsideExpiry"]
            and not any(r["windows"] for r in known.values())):
        for i in range(0, len(files), 36):
            scan(files[i:i+36])
        for row in known.values():
            for sym, window in row["windows"].items():
                if windows.setdefault(sym, window) != window:
                    raise ValueError(f"Conflicting {sym} exchange hours on {day}")
            for sym, point in row["points"].items():
                minute = point[0] // 60000
                series = points.setdefault(sym, {})
                if minute not in series or point[0] > series[minute][0]:
                    series[minute] = point
                    identities[sym, minute] = row.get("identities", {}).get(sym)
            for sym, quote in row["basis"].items():
                minute = quote[1] // 60000
                minutes = basis.setdefault(sym, {})
                previous = minutes.get(minute)
                if previous is None or (quote[5] is not None, quote[1], quote[0]) > (
                        previous[5] is not None, previous[1], previous[0]):
                    minutes[minute] = quote
    save(checkpoint, known)
    if recovery:
        from scripts.recovered_observations import merge_expiry
        token = contract_reference.current.set(reference)
        try:
            for sym, window in windows.items():
                merge_expiry(day, sym, window, points.setdefault(sym, {}), identities, recovery)
        finally:
            contract_reference.current.reset(token)
    series = {sym: [rows[m] for m in sorted(rows)] for sym, rows in points.items()}
    observations = {sym: [rows[m] for m in sorted(rows)] for sym, rows in basis.items()}
    settlements = settlement_reader(day, windows, cache) if windows else {}
    save(output / f"{day}-{group}.json", {"schema": 1, "day": day, "series": series, "windows": windows,
                                         "basis": observations, "settlements": settlements,
                                         "rates": parity_rates(day, observations, cache)})
    print(day, group, {sym: len(rows) for sym, rows in series.items()}, flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--day", type=date.fromisoformat, default=datetime.now(IST).date(),
                        help="Exchange session to rebuild from its verified captures (YYYY-MM-DD)")
    parser.add_argument("--cache", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    if args.day > datetime.now(IST).date():
        parser.error("The requested session is in the future")
    day = args.day.isoformat()
    recovery = None
    if os.environ.get("VL_RECOVERY_ENABLED") == "1":
        from scripts.recovered_observations import read_report
        recovery = read_report(day)
    failures = []
    for group in ("primary", "secondary"):
        try:
            with session_sources([group]) as readers:
                publish(group, readers[group], day, args.cache, args.output, recovery=recovery)
        except Exception as exc:
            failures.append(f"{group}: {type(exc).__name__}: {exc}")
    if failures:
        raise SystemExit("\n".join(failures))
