"""Import recorded, completed exchange sessions and remember verified source inventories."""
from argparse import ArgumentParser
from datetime import date, datetime, time, timedelta
from functools import lru_cache
from hashlib import sha256
import json
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory

import requests

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from scripts.import_replay_sessions import import_sessions  # noqa: E402
from scripts.public_artifact import fetch_json  # noqa: E402
from scripts.rebuild_backtest_archive import IST, PRIMARY, SECONDARY, published_closes  # noqa: E402
from scripts.replay_capture_source import fetch_captures, session_sources  # noqa: E402

GROUPS = {"primary": PRIMARY, "secondary": SECONDARY}
FIRST_SESSION = date(2026, 12, 4)  # The five-index manual archive was closed on this date.
BASE = ROOT / "archive/backtest/replay"
SESSION_GRACE = timedelta(minutes=30)


def save(path, value):
    next_file = path.with_suffix(".tmp")
    next_file.write_text(json.dumps(value, sort_keys=True, indent=2) + "\n", encoding="utf-8")
    next_file.replace(path)


@lru_cache(maxsize=64)
def exchange_windows(day):
    response = requests.get("https://api.upstox.com/v2/market/timings/" + day, timeout=(6, 25))
    response.raise_for_status()
    result = response.json()
    if result.get("status") != "success" or not isinstance(result.get("data"), list):
        raise ValueError("Invalid broker timing response")
    windows = {}
    for row in result["data"]:
        exchange = row["exchange"]
        if exchange in ("NFO", "BFO"):
            start = datetime.fromtimestamp(row["start_time"] / 1000, IST)
            end = datetime.fromtimestamp(row["end_time"] / 1000, IST)
            if start.date().isoformat() != day or end.date() != start.date() or end <= start:
                raise ValueError("Invalid derivative session timing")
            old_start, old_end = windows.get(exchange, (start, end))
            windows[exchange] = (min(old_start, start), max(old_end, end))
    return windows


def receipt_digest(files, closes, day):
    items = sorted((f["name"], f["size"], f["md5Checksum"]) for f in files)
    # Revisit the session when a daily close becomes available after the minute archive.
    marks = {s: [row for row in values if row[0] <= day][-31:] for s, values in closes.items()}
    return sha256(json.dumps([items, marks], sort_keys=True).encode()).hexdigest()


def process_group(group, directory, candles, research, now, errors, touched, explicit_day=None):
    state_file = directory / (group + "-imports.json")
    receipts = json.loads(state_file.read_bytes()) if state_file.is_file() else {}
    today = now.date()
    last = max((date.fromisoformat(d) for d in receipts), default=FIRST_SESSION)
    since = max(FIRST_SESSION, last - timedelta(days=7))
    days = [explicit_day] if explicit_day else [
        since + timedelta(days=i) for i in range((today - since).days + 1)]
    if not explicit_day:
        days.extend(date.fromisoformat(d) for d, r in receipts.items()
                    if d < str(since) and (r["missing"] or r.get("pendingDailyClose")))
    references = published_closes(GROUPS[group], candles, research)
    with session_sources((group,)) as sources:
        reader = sources[group]
        listings = reader.inventory(str(min(days)), str(max(days)))
        for day in sorted(set(days)):
            key = day.isoformat()
            try:
                times = exchange_windows(key)
                windows = {s: times[ex] for s in GROUPS[group]
                           if (ex := "BFO" if s == "SENSEX" else "NFO") in times}
                symbols = set(windows)
                files = listings.get(key, [])
                if not symbols:
                    if files:
                        raise ValueError("Captured files on a day without verified derivative timings")
                    continue
                ready = max(max(end for _, end in windows.values()) + SESSION_GRACE,
                            datetime.combine(day, time(16, 30), IST))
                if now < ready:
                    continue
                signature = receipt_digest(files, references, key)
                previous = receipts.get(key, {})
                if previous.get("digest") == signature:
                    print(group, key, "unchanged", previous["files"], "verified source files", flush=True)
                    missing = set(previous["missing"])
                elif files:
                    with TemporaryDirectory() as temp:
                        raw = Path(temp)
                        fetch_captures(reader, key, raw, files)
                        result = import_sessions(key, group, raw, directory / "replay", BASE,
                                                 candles, research, now=now, market_windows=windows)
                    if result.get("rejectedCaptures"):
                        raise ValueError("Import rejected one or more source captures")
                    available = set(result["availableSymbols"])
                    touched.update((key, symbol) for symbol in available)
                    missing = symbols - available
                    print(group, key, len(files), "source files;", "verified", sorted(available),
                          "updated", result["writtenSymbols"], flush=True)
                    for excluded in result.get("excludedExpiries", []):
                        print("Expiry withheld:", excluded, flush=True)
                else:
                    missing = symbols
                if signature != previous.get("digest"):
                    if not files and previous.get("files"):
                        raise ValueError("Previously recorded session missing from folder inventory")
                    pending = sorted(s for s in symbols if key not in dict(references.get(s, ())))
                    receipts[key] = {"files": len(files), "digest": signature, "missing": sorted(missing),
                                     "pendingDailyClose": pending}
                    save(state_file, receipts)
                if missing:
                    errors.append(f"{key} missing recorded prices for {', '.join(sorted(missing))}")
            except (OSError, ValueError, KeyError, RuntimeError, TypeError) as exc:
                # Keep failed older dates pending even if newer sessions succeed.
                if not receipts.get(key, {}).get("missing"):
                    receipts[key] = {**receipts.get(key, {}), "digest": None, "missing": list(GROUPS[group])}
                    save(state_file, receipts)
                errors.append(f"{key} {group} import failed ({type(exc).__name__}: {exc})")


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("--data", type=Path, required=True)
    parser.add_argument("--day", type=date.fromisoformat)
    parser.add_argument("--proof", required=True, type=Path)
    args = parser.parse_args()
    now = datetime.now(IST)
    if args.day and not FIRST_SESSION <= args.day <= now.date():
        parser.error("Session outside automatic import range")
    errors, touched = [], set()
    with TemporaryDirectory() as temp:
        history = []
        for name in ("daily-candle-history.json", "index-research.json"):
            path = Path(temp) / name
            try:
                save(path, fetch_json(name, 20_000_000, timeout=(8, 60)))
            except (OSError, ValueError, RuntimeError):
                print(f"Published {name} unavailable. Using dated repository references.", flush=True)
                path = ROOT / "docs" / name
            history.append(path if path.exists() else None)
        candles, research = history
        for group in GROUPS:
            try:
                process_group(group, args.data, candles, research, now, errors, touched, args.day)
            except (OSError, ValueError, KeyError, RuntimeError) as exc:
                errors.append(f"{group} unavailable ({type(exc).__name__}: {exc})")
    rows = {}
    for manifest in (BASE / "manifest.json", args.data / "replay/manifest.json"):
        for row in json.loads(manifest.read_bytes())["sessions"]:
            rows[row["date"], row["symbol"]] = row
    for symbol in PRIMARY + SECONDARY:
        touched.add(max(key for key in rows if key[1] == symbol))
    save(args.proof, [rows[key] for key in sorted(touched)])
    summary = "\n".join(errors)
    if summary:
        print(summary, file=sys.stderr)
        if os.getenv("GITHUB_STEP_SUMMARY"):
            with open(os.environ["GITHUB_STEP_SUMMARY"], "a", encoding="utf-8") as output:
                print("Outstanding archive gaps\n", summary, file=output)
    return int(bool(errors))


if __name__ == "__main__":
    sys.exit(main())
