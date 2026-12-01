"""Publish comparable 15:15 IST surfaces from a frozen, authenticated seed and accepted captures."""

from collections import defaultdict
from datetime import date, datetime, time, timedelta
from hashlib import sha256
import json
import math
from pathlib import Path
import re

from volatility_lab.backtest.hosted_paper import Capture
from volatility_lab.backtest.paper_worker import CAPTURE
from volatility_lab.core.market_calendar import IST
from volatility_lab.services.option_context import enrich_daily_context, history_norms
from volatility_lab.storage.unified_history import SEED_FIRST, SEED_END, SYMBOL_SPEC, capture_surface, daily_surface

CYCLES = {symbol: spec[0] for symbol, spec in SYMBOL_SPEC.items()}
METRICS = ("atm_iv_pct", "next_iv_pct", "term_slope_pp",
           *(f"{metric}_{k}_pp" for k in (2, 3, 5) for metric in ("skew", "butterfly")))
SEED_SCHEMA = "dhan-calibrated-1515-v1"
EXPIRY_EVIDENCE = {"calendar_and_traded_candles", "dated_catalogue_and_changing_open_interest"}


def seed_row(symbol, row):
    """The portable seed contains only calibrated daily aggregates from the frozen period."""
    day = date.fromisoformat(row["date"])
    minute = datetime.combine(day, time(15, 15), IST)
    available = datetime.fromisoformat(row["available_at"])
    expiry, expiry_source = row.get("expiry"), row.get("expiry_source")
    if (row["source"] != "dhan_historical" or row.get("symbol") != symbol
            or row["cycle"] != CYCLES[symbol]
            or not SEED_FIRST <= day.isoformat() <= SEED_END
            or row["minute"] != int(minute.timestamp()) or available.tzinfo is None or available < minute
            or not re.fullmatch("[0-9a-f]{64}", row["calibration_id"])):
        raise ValueError("Invalid calibrated seed observation")
    if expiry is not None:
        expiry_day = date.fromisoformat(expiry)
        next_day = datetime.combine(day + timedelta(days=1), time.min, IST)
        if (expiry != expiry_day.isoformat() or expiry_day < day or expiry_source not in EXPIRY_EVIDENCE
                or available < next_day):
            raise ValueError("Invalid dated expiry evidence in frozen seed")
    elif expiry_source is not None:
        raise ValueError("Unexpected expiry evidence for unresolved rolling series")
    out = dict(symbol=symbol, date=day.isoformat(), minute=row["minute"], available_at=available.isoformat(),
               source=row["source"], calibration_id=row["calibration_id"], expiry=expiry,
               expiry_source=expiry_source, cycle=CYCLES[symbol])
    for key in METRICS:
        value = row.get(key)
        if value is not None and (type(value) not in (float, int) or not math.isfinite(value)
                                  or (key.endswith("_pct") and value <= 0)):
            raise ValueError(f"Invalid daily surface metric {key}")
        out[key] = value
    return out


def export_seed(path):
    payload = {"schema": SEED_SCHEMA, "rows": {}}
    for symbol in CYCLES:
        payload["rows"][symbol] = [seed_row(symbol, row) for row in daily_surface(symbol, start=SEED_FIRST, end=SEED_END)
                                   if row["source"] == "dhan_historical"]
    if not any(payload["rows"].values()):
        raise ValueError("No calibrated Dhan daily surfaces available for export")
    content = json.dumps(payload, separators=(",", ":"), allow_nan=False).encode()
    Path(path).write_bytes(content)
    return sha256(content).hexdigest()


def read_seed(reader, folder, file_id, checksum):
    if not file_id and not checksum:
        return {symbol: [] for symbol in CYCLES}
    if not file_id or not re.fullmatch("[0-9a-f]{64}", checksum or ""):
        raise ValueError("Set both the private aggregate file ID and its pinned SHA-256")
    path = folder / "surface-seed.json"
    reader.download(Capture(path.name, file_id), path)
    content = path.read_bytes()
    if sha256(content).hexdigest() != checksum:
        raise ValueError("Frozen aggregate seed checksum mismatch")
    seed = json.loads(content)
    if seed.get("schema") != SEED_SCHEMA or set(seed["rows"]) != set(CYCLES):
        raise ValueError("Unknown historical surface seed")
    return {symbol: [seed_row(symbol, row) for row in seed["rows"][symbol]] for symbol in CYCLES}


def _archived_surface_report(report, name):
    """Interpret the first collector's start stamp only for historical surface publication."""
    if (report.get("schema") != 1 or report.get("status") != "complete"
            or report.get("source") or "nfo_session_validated" in report
            or not "2026-10-20" <= report["day"] <= "2026-11-13"):
        return report
    start = datetime.fromisoformat(report["retrieved_at"]).astimezone(IST)
    duration = report.get("fetch_seconds")
    if (name != start.strftime("%Y-%m-%d_snapshot_%H%M%S_complete.json.gz")
            or type(duration) not in (float, int) or not math.isfinite(duration) or not 0 < duration <= 600):
        return report
    # The legacy collector recorded fetch_seconds after all requests returned.
    finish = start + timedelta(seconds=duration)
    receipts = [datetime.fromisoformat(r["retrieved_at"]) for r in report["records"]]
    if not receipts or max(receipts) <= start:
        return report
    if min(receipts) < start or max(receipts) > finish:
        raise ValueError("Legacy receipt falls outside the recorded fetch")
    available = datetime.fromisoformat(report.get("available_at", finish.isoformat()))
    if available.tzinfo is None or available < finish:
        raise ValueError("Legacy capture availability precedes the completed fetch")
    # The writer did not record when it had finished assembling the archive.
    next_day = datetime.combine(start.date() + timedelta(days=1), time.min, IST)
    return {**report, "retrieved_at": finish.isoformat(), "available_at": max(available, next_day).isoformat()}


def archive_surfaces(files, read, through, as_of):
    """Filenames contain the serialized collector start. The adapter checks the actual chain minute."""
    candidates = defaultdict(dict)
    for item in files:
        match = CAPTURE.fullmatch(item.name)
        if not match or match[1] > through or item.size == 0:
            continue
        if item.name in candidates[match[1]] and candidates[match[1]][item.name] != item:
            raise ValueError("Ambiguous archive filename " + item.name)
        candidates[match[1]][item.name] = item
    for day, captures in sorted(candidates.items()):
        # The adapter requires both chain and record receipt in the target minute.
        # Earlier runs can cross into 15:15. Stop when a completed run predates it.
        target = datetime.combine(date.fromisoformat(day), time(15, 15), IST)
        latest = {}
        for name, item in sorted(captures.items(), reverse=True):
            if CAPTURE.fullmatch(name)[2] > "151559":
                continue
            try:
                original = read(item)
                report = _archived_surface_report(original, name)
            except ValueError:
                print("No accepted daily comparison from", item.name)
                continue
            completed = datetime.fromisoformat(report["retrieved_at"])
            if completed < target:
                break
            if completed > as_of:
                continue
            for symbol in CYCLES:
                row = capture_surface(report, symbol)
                if row is None:
                    continue
                at = datetime.fromisoformat(row["available_at"])
                if at > as_of:
                    continue
                order = (at, completed if report is not original else at)
                if symbol not in latest or order > latest[symbol][0]:
                    latest[symbol] = (order, row)
                elif order == latest[symbol][0] and row != latest[symbol][1]:
                    raise ValueError(f"Conflicting same-time {symbol} surfaces on {day}")
        for symbol, (_, row) in latest.items():
            yield symbol, row


def publication(seed, captures, data, through, as_of):
    by_symbol = {symbol: {} for symbol in CYCLES}
    for symbol, rows in seed.items():
        calibrations = {r["calibration_id"] for r in rows if r["source"] == "dhan_historical"}
        if len(calibrations) > 1:
            raise ValueError("Conflicting Dhan calibrations in one symbol's frozen surface seed")
        for row in rows:
            day = row["date"]
            if day > through or datetime.fromisoformat(row["available_at"]) > as_of:
                continue
            if day in by_symbol[symbol]:
                raise ValueError("Duplicate frozen surface date " + day)
            by_symbol[symbol][day] = row
    for symbol, row in captures:
        if row["date"] <= through and datetime.fromisoformat(row["available_at"]) <= as_of:
            by_symbol[symbol][row["date"]] = row

    result = {}
    for symbol, indexed in by_symbol.items():
        if not indexed:
            continue
        rows = enrich_daily_context(symbol, data, [indexed[day] for day in sorted(indexed)])
        current = rows[-1]
        norms = history_norms(rows, current, as_of=as_of)
        result[symbol] = {
            "cycle": current["cycle"], "through": current["date"], "source": current["source"],
            "available_at": current["available_at"], "expiry": current["expiry"],
            "expiry_source": current.get("expiry_source"),
            "atm_iv_pct": current["atm_iv_pct"], "calibration_id": current["calibration_id"],
            "norms": norms,
            "observations": [[r["date"], r["atm_iv_pct"], r["source"], r["calibration_id"]] for r in rows],
        }
    return result
