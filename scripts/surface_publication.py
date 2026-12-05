"""Publish comparable 15:15 IST surfaces from a frozen, authenticated seed and accepted captures."""

from collections import defaultdict
from datetime import date, datetime, time, timedelta
from hashlib import sha256
import json
import math
from pathlib import Path
import re

from volatility_lab.ingestion.capture_archive import CAPTURE, Capture
from volatility_lab.core.market_calendar import CalendarHorizonError, IST, session_window
from volatility_lab.services.option_context import enrich_daily_context, history_norms
from volatility_lab.storage.unified_history import SEED_FIRST, SEED_END, capture_surface, daily_surface
from volatility_lab.storage.surface_seed import CYCLES, METRICS as METRICS, SEED_SCHEMA, load_seed, seed_row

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
    return load_seed(path, checksum)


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


def _retain_chart_mark(by_symbol, symbol, mark, as_of):
    if not mark or datetime.fromisoformat(mark["available_at"]) > as_of:
        return
    day = mark["date"]
    marks = by_symbol.setdefault(symbol, {})
    old = marks.get(day)
    stamp = datetime.fromisoformat(mark["chain_at"])
    if old is None or stamp > datetime.fromisoformat(old["chain_at"]):
        marks[day] = mark
    elif stamp == datetime.fromisoformat(old["chain_at"]) and mark["atm_iv_pct"] != old["atm_iv_pct"]:
        raise ValueError(f"Conflicting closing IV for {symbol} on {day}")


def archive_observations(files, read, through, as_of, *, at_close=False, eod_marks=None, final_minute_marks=None):
    from scripts.close_surface_history import close_observation, front_close_mark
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
        # A collector start can precede the observed minute.
        target = datetime.combine(date.fromisoformat(day), time(15, 15), IST)
        if at_close:
            try:
                window = session_window(day)
            except CalendarHorizonError:
                continue
            if not window:
                continue
            target = window[1]
        first_minute = target - timedelta(minutes=1) if at_close and final_minute_marks is not None else target
        last_start = target.strftime("%H%M") + "59"
        latest = {}
        for name, item in sorted(captures.items(), reverse=True):
            if CAPTURE.fullmatch(name)[2] > last_start:
                continue
            try:
                original = read(item)
                report = _archived_surface_report(original, name)
            except ValueError:
                print("No accepted daily comparison from", item.name)
                continue
            completed = datetime.fromisoformat(report["retrieved_at"])
            if completed < first_minute:
                break
            if completed > as_of:
                continue
            for symbol in CYCLES:
                if at_close and final_minute_marks is not None and day not in (eod_marks or {}).get(symbol, {}):
                    mark = front_close_mark(report, symbol, first_minute, None)
                    _retain_chart_mark(final_minute_marks, symbol, mark, as_of)
                if completed < target:
                    continue
                row = close_observation(report, symbol, target) if at_close else capture_surface(report, symbol)
                if at_close and eod_marks is not None:
                    mark = front_close_mark(report, symbol, target, row)
                    _retain_chart_mark(eod_marks, symbol, mark, as_of)
                if row is None:
                    continue
                at = datetime.fromisoformat(row["available_at"])
                if at > as_of:
                    continue
                order = (at, completed if report is not original else at)
                if at_close:
                    order = (datetime.fromisoformat(row["Retrieved at"]), completed)
                if symbol not in latest or order > latest[symbol][0]:
                    latest[symbol] = (order, row)
                elif order == latest[symbol][0] and row != latest[symbol][1]:
                    raise ValueError(f"Conflicting same-time {symbol} surfaces on {day}")
        for symbol, (_, row) in latest.items():
            yield symbol, row


def archive_surfaces(files, read, through, as_of):
    return archive_observations(files, read, through, as_of)


def publication(seed, captures, data, through, as_of, *, symbols=CYCLES):
    by_symbol = {symbol: {} for symbol in symbols}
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
