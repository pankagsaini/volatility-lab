"""Import recorded, completed exchange sessions and remember verified source inventories."""
from argparse import ArgumentParser
from datetime import date, datetime, time, timedelta
from functools import lru_cache
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import subprocess
import sys
from tempfile import TemporaryDirectory

import requests

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from scripts.archive_watchdog import (  # noqa: E402
    FIRST_SESSION, PROOF_FROM, SCAN_DAYS, history_deferred, import_backlog, needs_proof, covered_by_primary,
)
from scripts.import_replay_sessions import (  # noqa: E402
    import_sessions, minute_coverage, trading_periods,
)
from scripts.public_artifact import fetch_json  # noqa: E402
from scripts.rebuild_backtest_archive import IST, PRIMARY, SECONDARY, published_closes  # noqa: E402
from scripts.replay_capture_source import fetch_captures, session_sources  # noqa: E402
from volatility_lab.core.market_calendar import session_window  # noqa: E402

GROUPS = {"primary": PRIMARY, "secondary": SECONDARY}
BASE = ROOT / "archive/backtest/replay"
SESSION_GRACE = timedelta(minutes=30)
COVERAGE_VERSION = 2


def scan_days(receipts, today, explicit_day=None):
    if explicit_day:
        return [explicit_day]
    recent = max(FIRST_SESSION, today - timedelta(days=SCAN_DAYS - 1))
    # Keep room for the latest two days even after a long outage. Recheck one
    # older failure per run, oldest attempt first and at most once per IST day.
    backlog = import_backlog(receipts, today)
    days = [d for d in backlog if str(d) not in receipts][:SCAN_DAYS - 3]
    retries = [d for d in backlog if str(d) in receipts and receipts[str(d)].get("retryOn") != str(today)]
    if retries:
        days.append(min(retries, key=lambda d: (receipts[str(d)].get("retryOn", ""), d)))
    # Upgrade at most one recent legacy inventory per group per run, newest
    # first. Older successful receipts are left for an explicit --day repair.
    upgrading = False
    day = today
    while day >= recent and len(days) < SCAN_DAYS:
        receipt = receipts.get(day.isoformat(), {})
        if receipt.get("digest") and receipt.get("coverageVersion") != COVERAGE_VERSION:
            if upgrading:
                day -= timedelta(days=1)
                continue
            upgrading = True
        days.append(day)
        day -= timedelta(days=1)
    return sorted(days)


def needs_coverage_retry(receipt):
    return any(row.get("bookMinutes", 0) < row.get("expectedMinutes", 1) for row in receipt.get("coverage", {}).values())


@lru_cache(maxsize=1)
def acknowledged_gaps():
    return json.loads((ROOT / "archive/backtest/acknowledged-capture-gaps.json").read_bytes())


def range_included(interval, approved):
    start, _, end = interval.partition("–")
    for known in approved:
        lower, _, upper = known.partition("–")
        if lower <= start <= (end or start) <= (upper or lower):
            return True
    return False


def routine_gap(day, coverage, previous, windows):
    """Only minor Google backup omissions with a verified full primary session."""
    if not coverage or set(coverage) != set(windows):
        return False
    for sym, row in coverage.items():
        total = row["expectedMinutes"]
        periods = windows[sym]
        start, end = periods[0][0], periods[-1][1]
        protected = max(start, min(end.replace(hour=15, minute=15), end - timedelta(minutes=15)))
        clocks = {v.strftime("%H:%M") for v in (start, end, protected)}
        losses = set()
        for kind, count in (("Native", row["nativeMinutes"]), ("Book", row["bookMinutes"])):
            gaps = row["missing"+kind+"Ranges"]
            if not 0 <= total-count <= 2 or len(gaps) != total-count:
                return False
            if any(not re.fullmatch(r"\d\d:\d\d", t) or t in clocks for t in gaps):
                return False
            losses.update(gaps)
        if not row.get("nativeClose") or not row.get("bookAtClose") or total < 100 or len(losses) > 2:
            return False
        # Do not absorb a newly lost or relocated minute from an earlier import.
        old = (previous or {}).get(sym)
        if old and any(set(row[k]) - set(old.get(k, ())) for k in ("missingBookRanges", "missingNativeRanges")):
            return False
    return True


def apply_review(group, key, row, files, windows, previous, review):
    """Bind the aggregated EOD proof to this exact Google inventory and receipt."""
    from scripts.recovery_evidence import inventory
    if (not review or not files or not row.get("digest") or row.get("missing") or row.get("retryOn")
            or review["expected"] != review["full"] or review.get(group) != inventory(key, group, files)
            or not routine_gap(key, row["coverage"], previous, windows)):
        return False
    if not any(v["missingBookRanges"] or v["missingNativeRanges"] for v in row["coverage"].values()):
        return False
    row["ivReview"] = {"run": review["run"], "digest": row["digest"]}
    return True


def coverage_gaps(group, day, coverage, previous=None):
    issues = []
    for sym, row in coverage.items():
        if row["bookMinutes"] == row["expectedMinutes"]:
            continue
        message = (f"{day} {sym}: {row['nativeMinutes']}/{row['expectedMinutes']} native minutes, "
                   f"{row['bookMinutes']} with a verified book; close book {'present' if row['bookAtClose'] else 'missing'}; "
                   f"minutes without books: {', '.join(row['missingBookRanges'])}")
        # Compare with the last committed receipt, never the one just written.
        # Keep reporting new/larger holes and missing collectors as failures.
        known = acknowledged_gaps().get(day, {}).get(sym)
        prior = (previous or {}).get(sym, {})
        if (row["bookAtClose"] and row["bookMinutes"] * 2 >= row["expectedMinutes"]
                and prior.get("expectedMinutes") == row["expectedMinutes"]
                and prior.get("bookMinutes", 0) > 0 and row["bookMinutes"] >= prior["bookMinutes"]
                and row["nativeMinutes"] >= prior.get("nativeMinutes", row["expectedMinutes"])):
            known = {**prior, "reason": "Previously reported in this session's verified import receipt."}
        if (known and row["missingBookRanges"]
                and all(range_included(r, known.get(key, [])) for key in ("missingNativeRanges", "missingBookRanges")
                        for r in row[key])):
            print("Documented historical coverage:", message, flush=True)
            if os.getenv("GITHUB_STEP_SUMMARY"):
                with open(os.environ["GITHUB_STEP_SUMMARY"], "a", encoding="utf-8") as output:
                    print(f"- Recorded gap — {message}. {known['reason']}", file=output)
        else:
            issues.append(message)
    return issues


def storage_alerts():
    primary = json.loads((ROOT / "volatility_lab/cloud/apps_script/sync_config.json").read_bytes())["web_app_url"]
    secondary = re.search(r"const url = '([^']+)'", (ROOT / "docs/scripts/index-pilot.js").read_text())[1]
    result = []
    for group, url in (("primary", primary), ("secondary", secondary)):
        try:
            reply = requests.get(url, params={"action":"status"}, timeout=(8, 30))
            reply.raise_for_status()
            status = reply.json().get("archive_storage")
        except (requests.RequestException, ValueError):
            status = None
        if status == "low":
            result.append(f"{group} archive owner has less than 2 GB of Drive capacity remaining")
        elif status != "ok":
            print(f"::warning::{group} owner storage status is unavailable", flush=True)
    return result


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
            windows.setdefault(exchange, []).append((start, end))
    result = {exchange: trading_periods(periods) for exchange, periods in windows.items()}
    # Upstox can apply the revised regular close retroactively. Both archived
    # exchanges had a 15:40 close before 7 Dec. Never infer a missing exchange
    # or replace a special or split schedule with regular hours.
    if FIRST_SESSION.isoformat() <= day < "2026-12-07":
        dated = session_window(day)
        for exchange, periods in result.items():
            if (dated and len(periods) == 1 and periods[0][0] == dated[0]
                    and dated[0].time() == time(9, 15) and dated[1].time() == time(15, 40)
                    and periods[0][1].time() == time(15, 45)):
                result[exchange] = trading_periods(dated)
    return result


def receipt_digest(files, closes, day, windows):
    items = sorted((f["name"], f["size"], f["md5Checksum"]) for f in files)
    # Revisit the session when a daily close becomes available after the minute archive.
    marks = {s: [row for row in values if row[0] <= day][-31:] for s, values in closes.items()}
    periods = {s: [[start.isoformat(), end.isoformat()] for start, end in hours] for s, hours in windows.items()}
    payload = [f"quote-evidence-v{COVERAGE_VERSION}", items, marks, periods]
    # Keep settled older imports intact. A pre-grid pass cannot certify an
    # inventory rebuilt under the stronger contract and session requirements.
    if day >= PROOF_FROM.isoformat():
        payload.append("full-session-grid-v1")
    return sha256(json.dumps(payload, sort_keys=True).encode()).hexdigest()


def current_receipt(receipt, signature, symbols):
    """Do not let a matching digest hide an incomplete coverage migration."""
    coverage = receipt.get("coverage")
    if (receipt.get("digest") != signature or receipt.get("coverageVersion") != COVERAGE_VERSION
            or not isinstance(coverage, dict) or set(coverage) != symbols
            or not isinstance(receipt.get("missing"), list)
            or not isinstance(receipt.get("pendingDailyClose"), list)):
        return False
    required = {"nativeMinutes", "expectedMinutes", "bookMinutes", "bookAtClose",
                "missingNativeRanges", "missingBookRanges"}
    paired = {"nativePoints", "atmTradePairs", "atmBookPairs", "atmTradePairsAt0922"}
    return all(isinstance(row, dict) and required <= row.keys()
               and (symbol in receipt["missing"] or paired <= row.keys())
               for symbol, row in coverage.items())


def process_group(group, directory, candles, research, now, errors, touched, explicit_day=None):
    state_file = directory / (group + "-imports.json")
    reviews = {}
    if evidence := os.getenv("IV_REVIEW_FILE"):
        reviews = json.loads(Path(evidence).read_bytes())
    receipts = json.loads(state_file.read_bytes()) if state_file.is_file() else {}
    today = now.date()
    days = scan_days(receipts, today, explicit_day)
    if not days:
        return
    sparse = (directory / ".git").exists() and subprocess.run(
        ["git", "-C", str(directory), "config", "--bool", "core.sparseCheckout"],
        capture_output=True, text=True, check=False,
    ).stdout.strip() == "true"
    cutoff = today - timedelta(days=SCAN_DAYS)
    if not explicit_day:
        gaps = sum(d <= str(cutoff) and needs_coverage_retry(row) for d, row in receipts.items())
        if gaps:
            print(f"{group}: {gaps} earlier sessions have recorded book gaps. "
                  f"See {state_file.name} and use the day input for targeted imports.", flush=True)

    def failed(key, exc):
        # Keep the verified digest and observations. Mark even a failed repair
        # for a later scan, without treating this attempt as new evidence.
        row = receipts.get(key, {})
        if not row.get("digest") and not row.get("missing") and not row.get("exchangeClosed"):
            row = dict(row, digest=None, missing=list(GROUPS[group]))
        receipts[key] = dict(row, retryOn=str(today))
        save(state_file, receipts)
        errors.append(f"{key} {group} import failed ({type(exc).__name__}: {exc})")

    references = published_closes(GROUPS[group], candles, research)
    with session_sources((group,)) as sources:
        reader = sources[group]
        # A corrupt legacy listing must not block current sessions.
        listings, listed = {}, []
        for batch in ([d for d in days if d > cutoff], [d for d in days if d <= cutoff]):
            if not batch:
                continue
            try:
                listings.update(reader.inventory(str(min(batch)), str(max(batch))))
                listed.extend(batch)
            except (OSError, ValueError, KeyError, RuntimeError, TypeError) as exc:
                for day in batch:
                    if day <= cutoff or str(day) in receipts:
                        failed(str(day), exc)
                errors.append(f"{group} source inventory unavailable ({type(exc).__name__})")
        for day in listed:
            key = day.isoformat()
            try:
                times = exchange_windows(key)
                windows = {s: trading_periods(times[ex]) for s in GROUPS[group]
                           if (ex := "BFO" if s == "SENSEX" else "NFO") in times}
                symbols = set(windows)
                files = listings.get(key, [])
                previous = receipts.get(key, {})
                if not symbols:
                    if files or previous.get("digest"):
                        raise ValueError("Captured files on a day without verified derivative timings")
                    if day < today and (previous.get("retryOn") or
                                        (not explicit_day and not previous.get("exchangeClosed"))):
                        receipts[key] = {"files": 0, "missing": [], "exchangeClosed": True}
                        save(state_file, receipts)
                    continue
                ready = max(max(hours[-1][1] for hours in windows.values()) + SESSION_GRACE,
                            datetime.combine(day, time(16, 30), IST))
                if now < ready:
                    continue
                if len(files) < previous.get("files", 0):
                    raise ValueError("Previously recorded captures missing from folder inventory")
                refresh = needs_proof(day, previous)
                if refresh and history_deferred(day, now):
                    print(group, key, "contract inventory refresh deferred for live capture", flush=True)
                    continue
                signature = receipt_digest(files, references, key, windows)
                unchanged = current_receipt(previous, signature, symbols) and not refresh
                if unchanged:
                    print(group, key, "unchanged", previous["files"], "verified source files", flush=True)
                    missing = set(previous["missing"])
                    coverage = previous["coverage"]
                elif files:
                    if sparse:
                        paths = [f"/replay/{sym}-{key}.json" for sym in GROUPS[group]]
                        subprocess.run(["git", "-C", str(directory), "sparse-checkout", "add", "--stdin"],
                                       input="\n".join(paths) + "\n", text=True, check=True)
                    with TemporaryDirectory() as temp:
                        raw = Path(temp)
                        fetch_captures(reader, key, raw, files)
                        verified = set(previous.get("coverage") or {}).difference(previous.get("missing") or [])
                        result = import_sessions(key, group, raw, directory / "replay", BASE,
                                                 candles, research, now=now, market_windows=windows,
                                                 required_symbols=verified)
                    if result.get("rejectedCaptures"):
                        raise ValueError("Import rejected one or more source captures")
                    available = set(result["availableSymbols"])
                    touched.update((key, symbol) for symbol in available)
                    missing = symbols - available
                    coverage = result["coverage"]
                    print(group, key, len(files), "source files;", "verified", sorted(available),
                          "updated", result["writtenSymbols"], flush=True)
                    for excluded in result.get("excludedExpiries", []):
                        print("Expiry withheld:", excluded, flush=True)
                else:
                    missing = symbols
                    coverage = {sym: minute_coverage(windows[sym], set(), set(), ()) for sym in symbols}
                if not unchanged:
                    pending = sorted(s for s in symbols if key not in dict(references.get(s, ())))
                    receipts[key] = {"files": len(files), "digest": signature, "missing": sorted(missing),
                                     "pendingDailyClose": pending, "coverageVersion": COVERAGE_VERSION, "coverage": coverage}
                    if files and result.get("recoveryProof"):
                        receipts[key]["recoveryProof"] = result["recoveryProof"]
                    save(state_file, receipts)
                row = receipts[key]
                if day <= cutoff and (missing or row["pendingDailyClose"]):
                    row["retryOn"] = str(today)
                    save(state_file, receipts)
                elif row.pop("retryOn", None):
                    save(state_file, receipts)
                if missing:
                    errors.append(f"{key} missing recorded prices for {', '.join(sorted(missing))}")
                prior = previous.get("coverage") if (previous.get("digest") and not previous.get("missing")
                                                     and previous.get("coverageVersion") == COVERAGE_VERSION) else None
                if apply_review(group, key, row, files, windows, prior, reviews.get(key)):
                    save(state_file, receipts)
                elif day > cutoff and row.pop("ivReview", None) is not None:
                    save(state_file, receipts)
                issues = coverage_gaps(group, key, coverage, prior)
                if covered_by_primary(key, row):
                    print(key, group, "Google omissions recorded. Primary IV and books verified by EOD run",
                          row["ivReview"]["run"], flush=True)
                else:
                    errors.extend(issues)
            except (OSError, ValueError, KeyError, RuntimeError, TypeError, subprocess.SubprocessError) as exc:
                failed(key, exc)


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
        if not manifest.exists():
            continue
        for row in json.loads(manifest.read_bytes())["sessions"]:
            rows[row["date"], row["symbol"]] = row
    save(args.proof, [rows[key] for key in sorted(touched)])
    errors.extend(storage_alerts())
    summary = "\n".join(errors)
    if summary:
        print(summary, file=sys.stderr)
        if os.getenv("GITHUB_STEP_SUMMARY"):
            with open(os.environ["GITHUB_STEP_SUMMARY"], "a", encoding="utf-8") as output:
                print("Outstanding archive gaps\n", summary, file=output)
    return int(bool(errors))


if __name__ == "__main__":
    sys.exit(main())
