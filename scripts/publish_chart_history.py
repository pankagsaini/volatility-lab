"""Rebuild the desk's completed daily observations when assembling the Pages artifact."""

import argparse
from collections import defaultdict
from datetime import date, datetime
from io import StringIO
import json
from hashlib import sha256
import os
from pathlib import Path
import re
import sys
import tempfile

import pandas as pd
import requests

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from scripts.dhan_chart_history import load_chart_seed
from scripts.daily_candle_history import validate
from scripts.publish_snapshot_history import SOURCE, average, pair, timestamp
from scripts.publish_live_state import write_state
from scripts.refresh_forecasts import attach_surface_references
from scripts.close_surface_history import reconstruct_close_history
from scripts.surface_publication import archive_observations, archive_surfaces, export_seed, publication, read_seed
from volatility_lab.storage.unified_history import SEED_FIRST, daily_surface, positive
from volatility_lab.ingestion.capture_archive import CAPTURE, Capture, DriveReader, DriveUnavailable, drive_token, read_report
from volatility_lab.core.market_calendar import CalendarHorizonError, IST, completed_session, research_session, session_window
from volatility_lab.ingestion.snapshot_risk import closing_risk_history

SYMBOLS = ("NIFTY", "BANKNIFTY")
HISTORY = re.compile(r"var REAL_HISTORICAL_1Y = (.*);")


def captured_iv(report, symbol, name):
    day = report["day"]
    expiries = report["catalogue"]["indices"][symbol]["option_expiries"]
    try:
        desk_day = research_session(timestamp(report["retrieved_at"])).isoformat()
    except CalendarHorizonError:
        # At the last sourced close the upcoming desk session is still unknown.
        return None
    front = min((expiry for expiry in expiries if expiry > desk_day), default=None)
    record = next((r for r in report["records"] if r["label"] == f"{symbol}|{front}"), None)
    if record is None:
        return None
    stamp = record.get("chain_retrieved_at") or record["retrieved_at"]
    captured = timestamp(stamp)
    age = (timestamp(report["retrieved_at"]) - captured).total_seconds()
    window = session_window(captured)
    if (not window or captured.astimezone(IST).date().isoformat() != str(day) or
            not window[0] <= captured.replace(second=0, microsecond=0) <= window[1] or not 0 <= age <= 120):
        return None
    chain = record["data"]
    spot = float(chain[0]["underlying_spot_price"])
    atm = min(chain, key=lambda row: (abs(float(row["strike_price"]) - spot), float(row["strike_price"])))
    iv = average(pair(atm))
    if iv is None:
        return None
    return dict(iv=iv, atm=float(atm["strike_price"]), expiry=front, snapshotId=stamp,
                archiveFile=name, ivSource=SOURCE)


def archive_marks(files, read, start, through):
    by_day = defaultdict(dict)
    for item in files:
        name = item.name
        if not CAPTURE.fullmatch(name) or not start <= name[:10] <= through or item.size == 0:
            continue
        day_files = by_day[name[:10]]
        if name in day_files and day_files[name] != item:
            raise ValueError(f"Ambiguous archive filename {name}")
        day_files[name] = item

    if not by_day:
        raise DriveUnavailable("No completed captures found in the chart history archive")

    for day, candidates in sorted(by_day.items()):
        found = set()
        for name in sorted(candidates, reverse=True):
            report = read(candidates[name])
            for symbol in SYMBOLS:
                if symbol not in found:
                    mark = captured_iv(report, symbol, name)
                    if mark:
                        yield day, symbol, mark
                        found.add(symbol)
            if len(found) == len(SYMBOLS):
                break


# First session covered by the private Upstox collector.
CHART_CUTOVER = "2026-10-20"


def daily_chart_history(seed, captures, symbols=SYMBOLS):
    by_day = {symbol: {day: [day, iv, "dhan_historical"] for day, iv in seed.get(symbol, [])}
              for symbol in symbols}
    for symbol, row in captures:
        day, expiry = row["date"], row["expiry"]
        if day < CHART_CUTOVER or row["source"] != "upstox_live" or not expiry or expiry < day:
            continue
        value = row["next_iv_pct"] if expiry == day else row["atm_iv_pct"]
        if positive(value):
            by_day[symbol][day] = [day, value, "upstox_live"]
    return {symbol: [rows[day] for day in sorted(rows)] for symbol, rows in by_day.items()}


def read_chart_history(reader, folder):
    local = os.getenv("ATM_CHART_SEED_PATH") if reader is None else None
    if reader is None:
        return load_chart_seed(Path(local).read_bytes(), os.getenv("ATM_CHART_SHA256")) if local else {}
    file_id = os.getenv("ATM_CHART_FILE_ID")
    checksum = os.getenv("ATM_CHART_SHA256")
    if not file_id or not re.fullmatch("[0-9a-f]{64}", checksum or ""):
        raise ValueError("Set both Dhan chart file ID and SHA-256")
    path = folder / "dhan-chart.json"
    reader.download(Capture(path.name, file_id), path)
    return load_chart_seed(path.read_bytes(), checksum)


class RejectedCapture(ValueError):
    """The downloaded bytes failed report validation, independent of transport availability."""


def archive_reader(reader, folder):
    # A rejected immutable capture may occur in both the 15:15 and closing scans.
    rejected = {}

    def read(item, historical=False):
        identity = (item, historical)
        if identity in rejected:
            raise RejectedCapture(rejected[identity])
        path = folder / item.name
        reader.download(item, path)
        try:
            return read_report(path, historical=historical)[0]
        except ValueError as exc:
            if item.md5 and len(rejected) < 512:
                rejected[identity] = str(exc)
                raise RejectedCapture(str(exc)) from exc
            raise
        finally:
            path.unlink()
    return read


def _observations(files, read, start, through, as_of, *, marks=True):
    def historical(item):
        return read(item, historical=True)

    latest = list(archive_marks(files, read, start, through)) if marks else []
    surfaces = list(archive_surfaces(files, historical, through, as_of))
    eod, final = {}, {}
    closes = list(archive_observations(files, historical, through, as_of, at_close=True,
                                       eod_marks=eod, final_minute_marks=final))
    return latest, surfaces, closes, eod, final


def _daily_observations(files, read, start, through, as_of, cache):
    """Cache aggregate marks only. Rebuild seed precedence, candle-dependent fits and norms every run."""
    from volatility_lab.core.market_calendar import CALENDAR_REVISION
    from volatility_lab.ingestion import capture_archive, google_archive_sync
    from volatility_lab.storage import close_forecasts, unified_history, iv_calibration, surface_seed
    from scripts import close_surface_history, publish_snapshot_history, surface_publication
    from volatility_lab.core import market_calendar, annual_calendar
    from volatility_lab.pricing import pricing_policy

    rules = sha256(CALENDAR_REVISION.encode())
    rules.update(Path(__file__).read_bytes())
    for module in (capture_archive, google_archive_sync, close_forecasts, unified_history,
                   iv_calibration, surface_seed, annual_calendar,
                   close_surface_history, publish_snapshot_history, surface_publication, market_calendar, pricing_policy):
        rules.update(Path(module.__file__).read_bytes())
    by_day = defaultdict(list)
    for item in files:
        if CAPTURE.fullmatch(item.name) and item.name[:10] <= through and item.size != 0:
            by_day[item.name[:10]].append(item)
    if not any(day >= start for day in by_day):
        raise DriveUnavailable("No completed captures found in the chart history archive")

    latest, surfaces, closes, eod, final = [], [], [], {}, {}
    saved = {}
    hits = 0
    for day, items in sorted(by_day.items()):
        eligible = (day < through and day < as_of.astimezone(IST).date().isoformat() and
                    all(i.file_id and i.size and re.fullmatch("[0-9a-f]{32}", i.md5 or "") for i in items))
        # Include every capture, even a late addition or a replacement with the same filename.
        digest = rules.copy()
        if eligible:
            identity = sorted((i.name, i.file_id, i.size, i.md5) for i in items)
            digest.update(json.dumps([day >= start, identity], separators=(",", ":")).encode())
        key = digest.hexdigest()
        prior = cache.get(day)
        if (eligible and prior and prior["key"] == key
                and datetime.fromisoformat(prior["checked"]) <= as_of):
            obs = prior["rows"]
            hits += 1
        else:
            def checked_read(item, historical=False):
                nonlocal eligible
                try:
                    report = read(item, historical=historical)
                except RejectedCapture:
                    # A checksum-verified rejection is deterministic for this validation revision.
                    raise
                except ValueError:
                    eligible = False
                    raise
                # Leave validation to the existing readers. Uncertain timestamps only prevent reuse.
                for field in ("retrieved_at", "available_at"):
                    if field in report:
                        try:
                            if datetime.fromisoformat(report[field]) > as_of:
                                eligible = False
                        except (TypeError, ValueError):
                            eligible = False
                return report

            obs = _observations(items, checked_read, start, through, as_of, marks=day >= start)
        if eligible:
            saved[day] = dict(key=key, checked=as_of.isoformat(), rows=obs)
        daily_latest, daily_surfaces, daily_closes, daily_eod, daily_final = obs
        latest.extend(daily_latest)
        surfaces.extend(daily_surfaces)
        closes.extend(daily_closes)
        for target, marks in ((eod, daily_eod), (final, daily_final)):
            for symbol, values in marks.items():
                target.setdefault(symbol, {}).update(values)
    cache.clear()
    cache.update(saved)
    print(f"Reused {hits} of {len(by_day)} daily capture summaries")
    return latest, surfaces, closes, eod, final


def publish(bundle_path, archive=None, root=ROOT, capture_days=None, prior_closes=None):
    html = (root / "docs/index.html").read_text(encoding="utf-8")
    history = json.loads(HISTORY.search(html)[1])
    rows = {sym: {r["d"]: r for r in history[sym]} for sym in SYMBOLS}
    # The checked-in series supplies the baseline. The build owns all subsequent sessions.
    start = min(max(sym_rows) for sym_rows in rows.values())
    as_of = datetime.now(IST)
    through = completed_session(as_of).isoformat()
    bundle = validate(json.loads(bundle_path.read_bytes()))

    def row(symbol, day):
        return rows[symbol].setdefault(day, {"d": day, "l": date.fromisoformat(day).strftime("%d %b"), "iv": None})

    frames = {}
    for symbol in SYMBOLS:
        candles = pd.read_csv(StringIO(bundle["files"][symbol.lower() + "_one_year.csv"]["csv"]))
        frames[symbol] = candles
        for day, metrics in closing_risk_history(candles, SEED_FIRST, through):
            row(symbol, day).update(c=metrics["close"], h10=metrics["hv10"], h20=metrics["hv20"],
                                    h30=metrics["hv30"], ew=metrics["ewma"], hvCloseDate=day)

    with tempfile.TemporaryDirectory(prefix="vl-history-") as tmp:
        if archive is None:
            if not os.getenv("CAPTURE_DRIVE_FOLDER_ID") or not os.getenv("CAPTURE_DRIVE_READER_JSON"):
                raise DriveUnavailable("Drive reader configuration unavailable")
            reader = DriveReader(os.environ["CAPTURE_DRIVE_FOLDER_ID"],
                                 drive_token(json.loads(os.environ.pop("CAPTURE_DRIVE_READER_JSON")), Path(tmp)))
            seed = read_seed(reader, Path(tmp), os.environ.get("UNIFIED_IV_SEED_FILE_ID"),
                             os.environ.get("UNIFIED_IV_SEED_SHA256"))
            chart_history = read_chart_history(reader, Path(tmp))
            files = list(reader.list_captures(SEED_FIRST))

            read = archive_reader(reader, Path(tmp))
        else:
            chart_history = read_chart_history(None, Path(tmp))
            seed = {symbol: daily_surface(symbol, end=through) for symbol in SYMBOLS}
            files = [Capture(path.name, "", path.stat().st_size) for path in archive.glob("*_complete.json.gz")
                     if SEED_FIRST <= path.name[:10] <= through]

            def read(item, historical=False):
                return read_report(archive / item.name, historical=historical)[0]

        if capture_days is None or archive is not None:
            observations = _observations(files, read, start, through, as_of)
        else:
            observations = _daily_observations(files, read, start, through, as_of, capture_days)
        from scripts.primary_publication import primary
        latest, captures, close_marks, eod_marks, final_minute_marks = primary(observations, through)
        for day, symbol, mark in latest:
            existing = row(symbol, day)
            if not existing.get("snapshotId") or timestamp(mark["snapshotId"]) >= timestamp(existing["snapshotId"]):
                existing.update(mark)
        # The verified bundle can be newer than the checkout on a retained-forecast build.
        for symbol in SYMBOLS:
            name = symbol.lower() + "_one_year.csv"
            (Path(tmp) / name).write_text(bundle["files"][name]["csv"], encoding="utf-8")
        surface = publication(seed, captures, Path(tmp), through, as_of)
        close_history = reconstruct_close_history(close_marks, frames, previous=prior_closes)
        for symbol in surface.keys() & eod_marks.keys():
            surface[symbol]["eod_observations"] = list(eod_marks[symbol].values())
        for symbol in surface.keys() & final_minute_marks.keys():
            surface[symbol]["final_minute_observations"] = [
                mark for day, mark in final_minute_marks[symbol].items() if day not in eod_marks.get(symbol, {})
            ]
        for symbol in surface.keys() & close_history.keys():
            surface[symbol]["close_history"] = close_history[symbol]

    for symbol in SYMBOLS:
        history[symbol] = [r for _, r in sorted(rows[symbol].items())]
        completed = [r for r in history[symbol] if start <= r["d"] <= through]
        iv_days = [r["d"] for r in completed if r.get("iv") is not None]
        close_days = [r["d"] for r in completed if r.get("hvCloseDate") == r["d"]]
        print(symbol, "archived IV sessions:", ", ".join(iv_days), "closing HV sessions:", ", ".join(close_days))
    encoded = json.dumps(history, separators=(",", ":"), allow_nan=False).replace("<", "\\u003c")
    html = HISTORY.sub(lambda _: f"var REAL_HISTORICAL_1Y = {encoded};", html, count=1)
    state = json.loads((root / "docs/live_state.json").read_bytes())
    state["surface_archive_status"] = "available"
    state["atm_iv_history"] = daily_chart_history(chart_history, captures)
    state["surface_history"] = surface
    state["surface_published_at"] = datetime.now(IST).isoformat()
    attach_surface_references(state, surface)
    write_state(html, state, root=root)


def publish_with_checkpoint(bundle, folder, *, archive=None, root=ROOT):
    """Keep integrity failures fatal. Reuse only a trusted build's dated history on outage."""
    checkpoint = folder / "history.json"
    checksum = folder / "history.sha256"
    capture_days, prior_closes = {}, {}
    if archive is None and checkpoint.exists() and checksum.exists():
        raw = checkpoint.read_bytes()
        if sha256(raw).hexdigest() == checksum.read_text(encoding="ascii").strip():
            verified = json.loads(raw)
            capture_days = verified.get("capture_days", {})
            prior_closes = {symbol: surface["close_history"] for symbol, surface in verified["surface"].items()
                            if surface.get("close_history")}
    try:
        publish(bundle, archive, root, capture_days, prior_closes)
    except (DriveUnavailable, requests.exceptions.ConnectionError, requests.exceptions.Timeout) as error:
        print("Archive unavailable:", error.__class__.__name__)
        html = (root / "docs/index.html").read_text(encoding="utf-8")
        state = json.loads((root / "docs/live_state.json").read_bytes())
        if checkpoint.exists() or checksum.exists():
            raw = checkpoint.read_bytes()
            if sha256(raw).hexdigest() != checksum.read_text(encoding="ascii").strip():
                raise ValueError("History checkpoint SHA-256 mismatch")
            saved = json.loads(raw)
            encoded = json.dumps(saved["history"], separators=(",", ":"), allow_nan=False).replace("<", "\\u003c")
            html, count = HISTORY.subn(lambda _: f"var REAL_HISTORICAL_1Y = {encoded};", html, count=1)
            if count != 1:
                raise ValueError("Missing chart history in dashboard template")
            state.update(surface_history=saved["surface"], surface_published_at=saved["published"],
                         atm_iv_history=saved.get("atm_iv_history", {}))
        # Without a saved build the pinned checkout still has its original observation dates.
        state["surface_archive_status"] = "retained" if state.get("surface_history") else "unavailable"
        attach_surface_references(state, {})
        write_state(html, state, root=root)
        return False
    html = (root / "docs/index.html").read_text(encoding="utf-8")
    state = json.loads((root / "docs/live_state.json").read_bytes())
    raw = json.dumps(dict(history=json.loads(HISTORY.search(html)[1]), surface=state["surface_history"],
                          capture_days=capture_days,
                          atm_iv_history=state["atm_iv_history"], published=state["surface_published_at"]), separators=(",", ":"), allow_nan=False).encode()
    folder.mkdir(parents=True, exist_ok=True)
    checkpoint.write_bytes(raw)
    checksum.write_text(sha256(raw).hexdigest(), encoding="ascii")
    return True


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--candles", type=Path, default=ROOT / "docs/daily-candle-history.json")
    parser.add_argument("--archive", type=Path, help="Read the local mirror of the private Drive archive")
    parser.add_argument("--export-seed", type=Path, help="Write calibrated daily seed rows from the private DB and print SHA-256")
    parser.add_argument("--checkpoint", type=Path, help="Verified aggregate history cache for an archive outage")
    args = parser.parse_args()
    if args.export_seed:
        print(export_seed(args.export_seed))
    elif args.checkpoint:
        updated = publish_with_checkpoint(args.candles, args.checkpoint, archive=args.archive)
        if os.getenv("GITHUB_OUTPUT"):
            with open(os.environ["GITHUB_OUTPUT"], "a", encoding="utf-8") as output:
                print(f"updated={str(updated).lower()}", file=output)
    else:
        publish(args.candles, args.archive)
