"""Publish traded exchange closing prices for dated, per-expiry EOD valuations."""
import argparse
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta
import json
import math
from pathlib import Path
import sys
from zipfile import BadZipFile

import requests

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from scripts.exchange_bhavcopy import SYMBOLS, exchange_file
from scripts.public_artifact import fetch_json
from scripts.publish_live_state import verify_forecast_availability
from scripts.refresh_pricing_inputs import checked_source_time, rate_check_time, source_dates
from volatility_lab.core.market_calendar import IST, completed_session, expiry_close, session_window
from volatility_lab.pricing.factsheet_sources import factsheet_url
from volatility_lab.pricing.pricing_policy import number
from volatility_lab.storage.collector_support import atomic_json

def instrument(rows, symbol, day):
    spots = set()
    legs = defaultdict(dict)
    futures = {}
    listed_futures = set()
    for r in rows:
        if r["TckrSymb"] != symbol:
            continue
        expiry = r["FininstrmActlXpryDt"]
        if expiry <= str(day):
            continue
        spot = number(r["UndrlygPric"])
        if spot and spot > 0:
            spots.add(spot)
        close, volume, oi = (number(r[k]) for k in ("ClsPric", "TtlTradgVol", "OpnIntrst"))
        traded = close if close and close > 0 and volume and volume > 0 else None
        if r["FinInstrmTp"] == "IDF":
            listed_futures.add(expiry)
            if traded:
                futures[expiry] = traded
            continue
        strike, side = number(r["StrkPric"]), r["OptnTp"]
        if strike and strike > 0 and side in ("CE", "PE"):
            if (strike, side) in legs[expiry]:
                raise ValueError("Duplicate closing option contract")
            legs[expiry][strike, side] = (traded, oi)
    if len(spots) != 1 or not legs:
        raise ValueError(f"Missing or inconsistent {symbol} closing series")
    contracts = {}
    for expiry, book in sorted(legs.items()):
        chain = [[k, *book.get((k, "CE"), (None, None)), *book.get((k, "PE"), (None, None))]
                 for k in sorted({strike for strike, _ in book})]
        contracts[expiry] = {"future": futures.get(expiry), "strikes": chain}
        # A later, same-month listed future identifies the earlier weekly series.
        # Missing volume on a listed monthly future does not make it a weekly.
        if expiry in listed_futures:
            contracts[expiry]["weekly"] = False
        elif symbol in ("NIFTY", "SENSEX") and any(
                d[:7] == expiry[:7] and d > expiry for d in listed_futures):
            contracts[expiry]["weekly"] = True
    return {"day": str(day), "as_of": session_window(day)[1].isoformat(), "spot": spots.pop(), "contracts": contracts}


def remember_forecasts(history, forecasts, generated, seen, source):
    """Record first availability separately for official and estimated horizons."""
    seen_day = seen.astimezone(IST).date().isoformat()
    for symbol, forecast in forecasts.items():
        training = forecast.get("training_through")
        stamp = forecast.get("generated_at") or generated
        try:
            released = datetime.fromisoformat(stamp)
            if released.tzinfo is None or released > seen or date.fromisoformat(training).isoformat() != training:
                continue
        except (TypeError, ValueError):
            continue
        values, estimates, counts = {}, {}, {}
        points = forecast.get("expiries", [])
        occurrences = Counter(p.get("expiry") for p in points if isinstance(p, dict) and isinstance(p.get("expiry"), str))
        for point in points:
            try:
                expiry = point["expiry"]
                if (point["training_through"] != training or occurrences[expiry] != 1
                        or date.fromisoformat(expiry).isoformat() != expiry or expiry < seen_day
                        or (expiry == seen_day and seen >= expiry_close(expiry))
                        or datetime.fromisoformat(point["as_of"]) > released):
                    continue
                verify_forecast_availability([point], require_estimates=True, released_at=released)
                if point.get("estimated_egarch") is not None and "sessions" not in point:
                    estimates[expiry] = point["estimated_egarch"]
                    counts[expiry] = point["estimated_sessions"]
                elif point.get("egarch") is not None:
                    values[expiry] = point["egarch"]
                    counts[expiry] = point["sessions"]
            except (KeyError, TypeError, ValueError, OverflowError):
                continue
        if values or estimates:
            releases = history.setdefault(symbol, [])
            releases.append(dict(training=training, generated_at=stamp, available_at=seen.isoformat(),
                                 source=source, values=values, estimates=estimates, sessions=counts))
            distinct = {}
            for receipt in sorted(releases, key=lambda r: datetime.fromisoformat(r["available_at"])):
                key = (receipt["training"], *(tuple(sorted(receipt.get(field, {}).items()))
                                               for field in ("values", "estimates", "sessions")))
                distinct.setdefault(key, receipt)
            days = sorted({key[0] for key in distinct})[-12:]
            history[symbol] = [r for r in distinct.values() if r["training"] in days]


def remember_atm_close(history, symbol, entry, seen):
    """Keep the two traded legs at the nearest strike of the first unexpired listing."""
    by_day = {r["day"]: r for r in history.get(symbol, [])}
    previous = by_day.pop(entry["day"], None)
    if previous:
        history[symbol] = list(by_day.values())
    if not entry.get("contracts") or entry.get("rate") is None:
        return
    expiry = min(entry["contracts"])
    spec = entry["contracts"][expiry]
    if expiry <= entry["day"]:
        return
    strikes = sorted(spec["strikes"], key=lambda r: abs(r[0] - entry["spot"]))
    if not strikes or (len(strikes) > 1 and abs(strikes[0][0]-entry["spot"]) == abs(strikes[1][0]-entry["spot"])):
        return
    pair = strikes[0]
    if not all(price is not None and price > 0 for price in (pair[1], pair[3])):
        return
    close = {**entry, "contracts": {expiry: {**spec, "strikes": [pair]}}}
    unchanged = previous and all(previous.get(k) == v for k, v in close.items())
    close["available_at"] = previous["available_at"] if unchanged else seen.isoformat()
    by_day[entry["day"]] = close
    history[symbol] = [by_day[d] for d in sorted(by_day)]


def closing_rate(archives, current, cutoff, now):
    """Retain checks for upcoming closes and select the latest known at this close."""
    observations = {}
    candidates = [row for archive in archives for row in archive.get("rate_observations", [])]
    for row in [*candidates, current]:
        try:
            checked = rate_check_time(row)
        except ValueError as exc:
            print("Ignoring invalid closing-rate receipt:", exc)
            continue
        if cutoff - timedelta(days=7) <= checked <= now:
            observations[checked] = row
    ordered = sorted(observations)
    eligible = [checked for checked in ordered if checked <= cutoff]
    selected = observations[eligible[-1]] if eligible else {}
    return [observations[checked] for checked in ordered], selected


def closing_dividends(symbol, candidates, cutoff, now):
    """Keep original evidence across builds, including checks made after this close."""
    observations = {}
    for row in candidates:
        try:
            checked = checked_source_time(row)
            dated = date.fromisoformat(row["as_of"])
            percent, model = number(row.get("yield_percent")), row.get("model_yield")
            if (checked > now or dated > checked.astimezone(IST).date()
                    or cutoff.date() - dated > timedelta(days=62)
                    or row.get("source") != factsheet_url(symbol, row["as_of"])
                    or percent is None or type(model) not in (int, float) or not 0 <= model <= .15
                    or not math.isclose(model, percent / 100)):
                continue
        except (ValueError, KeyError, TypeError):
            continue
        if checked in observations and any(
                observations[checked].get(k) != row.get(k) for k in ("as_of", "sha256", "model_yield")):
            raise ValueError(f"Conflicting {symbol} dividend evidence at {checked}")
        observations[checked] = row
    ordered = sorted(observations)
    eligible = [observations[t] for t in ordered if t <= cutoff and
                cutoff - datetime.fromisoformat(observations[t]["as_of"]).replace(tzinfo=IST) <= timedelta(days=62)]
    return [observations[t] for t in ordered], eligible[-1] if eligible else {}


def build(output, inputs, research, day, checkpoint=None):
    now = datetime.now(IST)
    prior = json.loads(output.read_bytes()) if output.is_file() else {"schema": 1, "indices": {}}
    history = prior.setdefault("forecast_releases", {})
    closes = prior.setdefault("historical_atm_closes", {})
    bundled_indices = prior["indices"].copy()
    retained = [json.loads(checkpoint.read_bytes())] if checkpoint and checkpoint.is_file() else []
    try:
        retained.append(fetch_json(output.name, 4_000_000))
    except (OSError, ValueError, KeyError, RuntimeError) as exc:
        print("Prior closing publication unavailable:", type(exc).__name__)
    for remote in retained:
        if remote["schema"] == 1:
            for sym, entries in remote.get("historical_atm_closes", {}).items():
                saved = {r["day"]: r for r in closes.get(sym, [])}
                for row in entries:
                    if row["day"] not in saved or datetime.fromisoformat(row["available_at"]) > datetime.fromisoformat(saved[row["day"]]["available_at"]):
                        saved[row["day"]] = row
                closes[sym] = [saved[d] for d in sorted(saved)]
            for sym, releases in remote.get("forecast_releases", {}).items():
                existing = history.setdefault(sym, [])
                existing.extend(r for r in releases if r not in existing)
            for sym, entry in remote["indices"].items():
                if entry["day"] >= prior["indices"].get(sym, {}).get("day", ""):
                    prior["indices"][sym] = entry
    for symbol, entry in bundled_indices.items():
        if entry["day"] < prior["indices"][symbol]["day"] and all(r["day"] != entry["day"] for r in closes.get(symbol, [])):
            remember_atm_close(closes, symbol, entry, now)
    for symbol, entry in prior["indices"].items():
        remember_atm_close(closes, symbol, entry, now)
    for filename in ("live_state.json", "index-research.json"):
        try:
            state = fetch_json(filename, 12_000_000)
            forecasts = state["forecasts"] if filename == "live_state.json" else {
                sym: entry["forecast"] for sym, entry in state["indices"].items()}
            remember_forecasts(history, forecasts, state.get("forecast_update", {}).get("generated_at"),
                               datetime.now(IST), "https://raw.githubusercontent.com/pankagsaini/volatility-lab/public-site/"+filename)
        except (OSError, ValueError, KeyError, RuntimeError) as exc:
            print(filename, "forecast receipts retained:", type(exc).__name__)
    source_dates(inputs, now)
    cutoff = session_window(day)[1]
    receipt_file = checkpoint.with_name("replay-pricing.json") if checkpoint else None
    receipts = json.loads(receipt_file.read_bytes()) if receipt_file and receipt_file.is_file() else []
    archives = [prior, *retained]
    prior["rate_observations"], rate = closing_rate(
        [*archives, {"rate_observations": [r["rate"] for r in receipts if "rate" in r]}],
        inputs["rate"], cutoff, now)
    dividends, selected = {}, {}
    for symbol in sorted(set.union(*SYMBOLS.values())):
        candidates = [row for source in archives
                      for row in source.get("dividend_observations", {}).get(symbol, [])]
        candidates.extend(r["dividends"][symbol] for r in receipts if symbol in r.get("dividends", {}))
        candidates.extend((inputs["dividends"].get(symbol), research["indices"].get(symbol, {}).get("dividend")))
        dividends[symbol], selected[symbol] = closing_dividends(symbol, candidates, cutoff, now)
    prior["dividend_observations"] = dividends
    with ThreadPoolExecutor(max_workers=2) as pool:
        fetched = {ex: pool.submit(exchange_file, ex, day) for ex in SYMBOLS}
        for exchange, names in SYMBOLS.items():
            try:
                url, digest, rows = fetched[exchange].result()
            except (OSError, ValueError, BadZipFile, requests.RequestException) as exc:
                print(exchange, "closing file pending:", type(exc).__name__)
                continue
            for s in sorted(names):
                try:
                    e = instrument(rows, s, day)
                except ValueError as exc:
                    print(s, exc)
                    continue
                if prior["indices"].get(s, {}).get("day", "") > str(day):
                    continue
                e.update(exchange=exchange, source=url, sha256=digest)
                prior["indices"][s] = e
    # Apply the same as-of rate even if an exchange file was retained during an outage.
    for symbol, entry in prior["indices"].items():
        if entry["day"] == str(day):
            div = selected[symbol]
            entry.update(dividend=div.get("model_yield"), dividend_source=div.get("source"),
                         dividend_checked_at=div.get("checked_at"), dividend_sha256=div.get("sha256"),
                         dividend_as_of=div.get("as_of"))
            entry.update(rate=rate.get("model_rate"), rate_source=rate.get("source"),
                         rate_checked_at=rate.get("checked_at"), rate_sha256=rate.get("sha256"))
            remember_atm_close(closes, symbol, entry, now)
    if set(prior["indices"]) != set.union(*SYMBOLS.values()):
        raise ValueError("No verified closing archive for one or more indices")
    prior["published_at"] = datetime.now(IST).isoformat()
    atomic_json(output, prior)
    if checkpoint:
        checkpoint.parent.mkdir(parents=True, exist_ok=True)
        atomic_json(checkpoint, prior)


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--output", type=Path, default=ROOT/"docs/eod-chains.json")
    p.add_argument("--pricing", type=Path, default=ROOT/"docs/pricing-inputs.json")
    p.add_argument("--checkpoint", type=Path, help="Last successful build’s dated closing chains and receipts")
    args = p.parse_args()
    build(args.output, json.loads(args.pricing.read_bytes()), json.loads((ROOT/"docs/index-research.json").read_bytes()),
          completed_session(datetime.now(IST)), args.checkpoint)
