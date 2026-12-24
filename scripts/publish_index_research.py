"""Publish completed daily risk, listed expiries and observed research marks for the secondary feed."""
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from datetime import date, datetime, timedelta
import gzip
from hashlib import sha256
import json
from pathlib import Path
import re
import sys
from tempfile import TemporaryDirectory
from urllib.parse import quote

import pandas as pd
import requests

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from scripts.close_surface_history import close_observation, front_close_mark, reconstruct_close_history
from scripts.index_dividends import dividend
from scripts.public_artifact import fetch_json
from scripts.publish_chart_history import daily_chart_history
from scripts.publish_index_pilot_history import KEYS
from scripts.publish_live_state import build_catalog, verify_forecast_availability, withhold_provisional_forecasts
from scripts.refresh_forecasts import attach_surface_references, fetch, restore_completed_close
from scripts.surface_publication import publication
from volatility_lab.core.market_calendar import (
    CALENDAR_REVISION, IST, LAST_SOURCED_HOLIDAY_YEAR, CalendarHorizonError,
    completed_session, is_trading_day, require_sourced,
)
from volatility_lab.forecasting.expiry_forecast import TERM_VERSION
from volatility_lab.core.market_data import candles_to_frame
from volatility_lab.core.vol_lib import validate_ohlc
from volatility_lab.ingestion.snapshot_risk import closing_risk_history
from volatility_lab.storage.unified_history import capture_surface

OUTPUT = ROOT / "docs/index-research.json"
FEED = re.search(r"const url = '([^']+)'", (ROOT / "docs/scripts/index-pilot.js").read_text()).group(1)


def relay(action, **params):
    limit = 20_000_000 if action in ("latest", "mark") else 1_000_000
    with requests.get(FEED, params={"action": action, **params}, timeout=(8, 40), stream=True) as response:
        response.raise_for_status()
        body = bytearray()
        for chunk in response.iter_content(65536):
            if len(body) + len(chunk) > limit:
                raise ValueError("Secondary relay response exceeds the size limit")
            body.extend(chunk)
        return json.loads(body)


def exchange_listings(exchange, day):
    url = f"https://assets.upstox.com/market-quote/instruments/exchange/{exchange}.json.gz"
    response = requests.get(url, timeout=(8, 40))
    response.raise_for_status()
    indices = {symbol: {} for symbol, key in KEYS.items() if key.startswith(exchange + "_")}
    symbols = {KEYS[s]: s for s in indices}
    invalid = set()
    for row in json.loads(gzip.decompress(response.content)):
        sym = symbols.get(row.get("underlying_key"))
        if not sym or row.get("instrument_type") not in ("CE", "PE"):
            continue
        expiry = datetime.fromtimestamp(row["expiry"]/1000, IST).date().isoformat()
        if expiry < day:
            continue
        spec = {"weekly": row["weekly"], "lot_size": row["lot_size"]}
        if type(spec["weekly"]) != bool or not spec["lot_size"] > 0 or indices[sym].setdefault(expiry, spec) != spec:
            invalid.add(sym)
    result = {}
    for sym, contracts in indices.items():
        monthly = sorted(e for e in contracts if not contracts[e]["weekly"])[:3]
        if sym in invalid or not monthly:
            continue
        result[sym] = {e: contracts[e] for e in sorted(contracts) if e <= monthly[-1] and (sym == "SENSEX" or e in monthly)}
    return result


def daily_frame(symbol, through, archive, earliest_close=None, saved=None, digest=None):
    key = KEYS[symbol]
    if archive:
        manifest = json.loads((archive/"coverage.json").read_bytes())
        record, = (r for r in manifest["files"] if r["unit"] == "days" and r["symbol"] == symbol)
        path = (archive/record["file"].replace("\\", "/")).resolve()
        if not path.is_relative_to(archive.resolve()):
            raise ValueError("Archive path outside historical folder")
        raw = path.read_bytes()
        if sha256(raw).hexdigest() != record["sha256"]:
            raise ValueError("Historical archive checksum mismatch")
        saved = json.loads(gzip.decompress(raw))
        if (saved["instrument_key"], saved["provider"], saved["unit"], saved["interval"]) != (key, "Upstox", "days", 1):
            raise ValueError("Incorrect candle source")
        candles = saved["candles"]
    else:
        instrument = quote(key, safe="")
        start = (earliest_close or through) - timedelta(days=1250)
        base = "https://api.upstox.com/v3/historical-candle/"
        candles = fetch(f"{base}{instrument}/days/1/{through}/{start}", {})["data"]["candles"]
        if not any(r[0][:10] == str(through) for r in candles):
            bars = fetch(f"{base}intraday/{instrument}/days/1", {})["data"]["candles"]
            candles.extend(r for r in bars if r[0][:10] == str(through))
    frame = candles_to_frame(candles, through)
    if not archive and frame.Date.iloc[-1].date() < through and saved is not None:
        frame = restore_completed_close(validate_ohlc(frame), symbol, through, saved, digest).reset_index()
    frame.Date = pd.to_datetime(frame.Date).dt.strftime("%Y-%m-%d")
    if frame.Date.iloc[-1] != str(through) or len(frame) < 501:
        raise ValueError(f"Incomplete {symbol} closing history")
    # A gap between actual sessions would turn a multi-day change into one return.
    observed = set(frame.Date)
    first = min(frame.Date.iloc[-min(751,len(frame))], max(frame.Date.iloc[0], "2025-01-01"))
    for day in pd.date_range(first, through):
        trading = is_trading_day(day.date(), include_special=True)
        if not trading and str(day.date()) in observed:
            raise ValueError(f"Unexpected {symbol} daily bar on closed session {day.date()}")
        if trading and str(day.date()) not in observed:
            raise ValueError(f"Missing session {day.date()} in {symbol}")
    return frame


def read_mark(name, stamp):
    report = relay("mark", key=name)
    day, slot = name.split("_", 1)
    if (report.get("feed"), report.get("day"), report.get("retrieved_at")) != ("index-pilot", day, stamp) or report.get("status") not in ("complete", "partial"):
        raise ValueError("Mismatched capture reference")
    expected = "1515" if slot == "1515" else "close"
    if report.get("capture_slot") != expected:
        raise ValueError("Incorrect research minute")
    rows, eod = {}, {}
    session = report["exchange_session"]
    for sym in KEYS:
        exchange = "BFO" if sym == "SENSEX" else "NFO"
        if sym not in report["catalogue"]["indices"] or slot not in ("1515", "close", "close_"+exchange):
            continue
        if expected == "1515":
            row = capture_surface(report, sym)
        else:
            window = session.get("exchanges", {}).get(exchange, session)
            origin = datetime.fromtimestamp(window["end"]/1000, IST)
            row = close_observation(report, sym, origin)
            if mark := front_close_mark(report, sym, origin, row):
                eod[sym] = mark
        if row:
            rows[sym] = row
    return {"stamp": stamp, "rows": rows, "eod": eod}


def refresh_marks(bundle, through):
    marks = bundle.setdefault("marks", {})
    response = relay("marks")
    if response.get("feed") != "index-pilot" or not isinstance(response.get("marks"), dict):
        raise ValueError("No verified capture index")
    for name, stamp in sorted(response["marks"].items()):
        if not re.fullmatch(r"\d{4}-\d{2}-\d{2}_(1515|close(?:_BFO|_NFO)?)", name) or name[:10] > str(through):
            continue
        if marks.get(name, {}).get("stamp") == stamp and ("_close" not in name or "eod" in marks[name]):
            continue
        try:
            marks[name] = read_mark(name, stamp)
        except (ValueError, KeyError, TypeError, OSError, RuntimeError) as exc:
            print("Research mark pending retry:", name, type(exc).__name__)
    cutoff = max("2025-01-01", str(through - timedelta(days=730)))
    bundle["marks"] = {k: v for k, v in marks.items() if k[:10] >= cutoff}


def build(output=OUTPUT, archive=None, checkpoint=None):
    now = datetime.now(IST)
    through = completed_session(now)
    baseline = json.loads(output.read_bytes()) if output.exists() else {"schema": 1, "indices": {}, "marks": {}}
    # This versioned baseline carries the verified Dhan backfill across Pages rebuilds.
    historical = {sym: [[day, iv] for day, iv, source in entry.get("atm_iv_history", [])
                        if source == "dhan_historical"] for sym, entry in baseline["indices"].items()}
    # Keep one real completed bar per index in the existing private checkpoint.
    # The previously published training digest must match before reuse.
    forecast_closes = {}
    if checkpoint and checkpoint.is_file():
        cached = json.loads(checkpoint.read_bytes())
        saved = cached.pop("forecast_closes", {})
        if isinstance(saved, dict):
            forecast_closes = {s: saved[s] for s in KEYS if s in saved}
        if cached.get("schema") == 1 and set(cached["indices"]) == set(KEYS) and cached["published_at"] > baseline.get("published_at", ""):
            baseline = cached
    try:
        previous = fetch_json(output.name, 12_000_000)
        if previous["schema"] == 1 and set(previous["indices"]) == set(KEYS) and previous["published_at"] > baseline.get("published_at", ""):
            baseline = previous
    except (ValueError, KeyError, OSError, RuntimeError) as exc:
        print("Prior publication:", type(exc).__name__)
    try:
        require_sourced(now.date())
    except CalendarHorizonError:
        if set(baseline["indices"]) != set(KEYS) or not baseline.get("published_at") or any(
                not entry.get("series") or not entry.get("forecast", {}).get("training_through")
                for entry in baseline["indices"].values()):
            raise ValueError("No dated secondary research publication to retain")
        baseline["calendar_status"] = f"Awaiting sourced {now.year} calendar"
        return write_research(output, checkpoint, baseline, historical, forecast_closes)
    try:
        refresh_marks(baseline, through)
    except (ValueError, KeyError, OSError, RuntimeError) as exc:
        print("Retaining dated research marks:", type(exc).__name__)
    from scripts.primary_publication import secondary
    secondary(baseline, through)
    with TemporaryDirectory() as folder, ThreadPoolExecutor(max_workers=8) as pool:
        data = Path(folder)
        frames = {}
        for s in KEYS:
            dated = [date.fromisoformat(k[:10]) for k, v in baseline["marks"].items() if "_close" in k and s in v["rows"]]
            previous = baseline["indices"].get(s, {})
            current = previous.get("forecast", {}).get("training_through") == str(through)
            frames[s] = pool.submit(daily_frame, s, through, archive, min(dated, default=through),
                                    forecast_closes.get(s) if current else None, previous.get("training_digest"))
        yields = {s: pool.submit(dividend, s, now) for s in KEYS}
        markets = {e: pool.submit(exchange_listings, e, now.date().isoformat()) for e in ("NSE", "BSE")}
        for sym, key in KEYS.items():
            entry = baseline["indices"].setdefault(sym, {})
            try:
                item = yields[sym].result()
                if item["as_of"] >= entry.get("dividend", {}).get("as_of", ""):
                    entry["dividend"] = item
            except Exception as exc:
                print(sym, "dividend retained:", type(exc).__name__)
            entry = deepcopy(entry)  # Commit this index only after all of its derived tables succeed.
            try:
                frame = frames[sym].result()
                contracts = markets[key[:3]].result()[sym]
                csv = frame.to_csv(index=False, lineterminator="\n")
                (data / (sym.lower()+"_one_year.csv")).write_bytes(csv.encode())
                digest = sha256(frame.tail(751).to_csv(index=False, lineterminator="\n").encode()).hexdigest()
                cached = entry.get("forecast", {}).get("expiries", [])
                try:
                    verify_forecast_availability(cached, require_estimates=True)
                    complete = {row["expiry"] for row in cached} == {d for d in contracts if d > str(through)}
                except (ValueError, KeyError, TypeError):
                    complete = False
                if (not complete or digest != entry.get("training_digest") or sorted(contracts) != sorted(entry.get("contracts", {}))
                        or entry.get("forecast_version") != [TERM_VERSION, LAST_SOURCED_HOLIDAY_YEAR, CALENDAR_REVISION]):
                    catalog = {sym: [{"expiry": d} for d in contracts]}
                    forecast = build_catalog(catalog, data, now)["forecasts"][sym]
                    verify_forecast_availability(forecast["expiries"], require_estimates=True)
                    entry.update(forecast=dict(forecast, generated_at=datetime.now(IST).isoformat()), training_digest=digest,
                                 forecast_version=[TERM_VERSION, LAST_SOURCED_HOLIDAY_YEAR, CALENDAR_REVISION])
                entry["contracts"] = contracts
                entry["listing_day"] = now.date().isoformat()
                start = max("2025-01-01", str(through-timedelta(days=730)))
                entry["series"] = [[d, r["close"], *(round(r[k], 4) for k in ("hv10", "hv20", "hv30", "ewma"))]
                                   for d, r in closing_risk_history(frame, start, str(through))]
                marks = baseline["marks"]
                surfaces = [(sym, v["rows"][sym]) for k, v in marks.items() if k.endswith("_1515") and sym in v["rows"]]
                closes = [(sym, v["rows"][sym]) for k, v in marks.items() if "_close" in k and sym in v["rows"]]
                surface = publication({}, surfaces, data, str(through), now, symbols=[sym]).get(sym, {})
                surface["eod_observations"] = [v["eod"][sym] for v in marks.values() if sym in v.get("eod", {})]
                prior_close = entry.get("surface", {}).get("close_history")
                if closes:
                    fitted = reconstruct_close_history(closes, {sym: frame}, previous={sym: prior_close or {}},
                                                       training_limit=751)
                    if sym in fitted:
                        surface["close_history"] = fitted[sym]
                entry["surface"] = surface
                attach_surface_references({"forecasts": {sym: entry["forecast"]}}, {sym: surface} if surfaces else {})
                forecast_closes[sym] = list(next(frame.tail(1).itertuples(index=False, name=None)))
                baseline["indices"][sym] = entry
                print(sym, through, len(frame)-1, "returns;", len(contracts), "listed expiries;", len(surfaces), "15:15 marks")
            except Exception as exc:
                print(sym, "research refresh:", type(exc).__name__, str(exc)[:160])
                if not baseline["indices"][sym].get("series"):
                    raise
    baseline["published_at"] = datetime.now(IST).isoformat()
    baseline.pop("calendar_status", None)
    write_research(output, checkpoint, baseline, historical, forecast_closes)


def write_research(output, checkpoint, baseline, historical, closes=None):
    captures = [(sym, row) for key, mark in baseline["marks"].items() if key.endswith("_1515")
                for sym, row in mark["rows"].items() if sym in KEYS]
    for sym, rows in daily_chart_history(historical, captures, KEYS).items():
        baseline["indices"][sym]["atm_iv_history"] = rows
    # Retained publications may predate the sourced-calendar requirement.
    for entry in baseline["indices"].values():
        withhold_provisional_forecasts(entry.get("forecast", {}).get("expiries", []))
    baseline.pop("forecast_closes", None)
    text = json.dumps(baseline, separators=(",", ":"), allow_nan=False)
    output.with_suffix(".tmp").write_text(text, encoding="utf-8")
    output.with_suffix(".tmp").replace(output)
    if checkpoint:
        checkpoint.parent.mkdir(parents=True, exist_ok=True)
        private = dict(baseline, forecast_closes=closes or {})
        checkpoint.write_text(json.dumps(private, separators=(",", ":"), allow_nan=False), encoding="utf-8")


if __name__ == "__main__":
    import argparse
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--archive", type=Path, help="Bootstrap from the existing historical Drive")
    parser.add_argument("--checkpoint", type=Path, help="Last verified master publication")
    args = parser.parse_args()
    build(archive=args.archive, checkpoint=args.checkpoint)
