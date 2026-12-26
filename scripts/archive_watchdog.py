"""Start a missed post-close import or candle pass from the capture health check."""

from datetime import date, datetime, time, timedelta
from functools import cache
from hashlib import sha256
import json
import os
import subprocess

from scripts.check_capture_health import GROUPS, IST, fetch, sessions
from volatility_lab.core.market_calendar import HOLIDAYS, LAST_SOURCED_HOLIDAY_YEAR, SPECIAL_SESSIONS, session_window

ARCHIVE = "session-archive.yml"
RECOVERY = "recover-archive-candles.yml"
HOUR = timedelta(hours=1)
FIRST_SESSION = date(2026, 12, 4)  # Last session in the five-index manual archive.
# The last open inventory at the introduction of full-session contract checks.
PROOF_FROM = date(2026, 12, 17)
SCAN_DAYS = 7


def needs_proof(day, row):
    """Rebuild a legacy gap inventory once. An explicit null grid is an audited failure."""
    if day < PROOF_FROM or not row.get("digest") or not row.get("files"):
        return False
    proofs = row.get("recoveryProof") or {}
    for symbol, coverage in row.get("coverage", {}).items():
        if coverage.get("missingNativeRanges"):
            proof = proofs.get(symbol)
            if not isinstance(proof, dict) or "grid" not in proof or not proof.get("periods"):
                return True
    return False


def history_start(day):
    """Earliest historical attempt, not evidence that the broker has published."""
    return datetime.combine(day + timedelta(days=1), time(7, 15), IST)


def history_deferred(day, now):
    """Keep the same-day intraday route and reserve the live session for IV."""
    return day != now.date() and (now < history_start(day) or time(8, 30) <= now.time() < time(16, 30))


def holiday_candidate(target, now):
    """The only daytime exception is a dated, recent historical request on a sourced holiday."""
    today = now.date()
    return (time(8, 30) <= now.time() < time(16, 30)
            and today - timedelta(days=SCAN_DAYS) <= target < today
            and today.year <= LAST_SOURCED_HOLIDAY_YEAR and today in HOLIDAYS
            and today not in SPECIAL_SESSIONS and session_window(today) is None)


def confirmed_holiday(target, now, calendar=sessions):
    """Never infer closure from empty timings or an unavailable calendar alone."""
    today = now.date()
    try:
        if not holiday_candidate(target, now) or calendar(today) != {"NFO": [], "BFO": []}:
            return False
        response = fetch("https://api.upstox.com/v2/market/holidays/" + today.isoformat())
        record, = response["data"]
        closed = record["closed_exchanges"]
        return (response["status"] == "success" and record["date"] == today.isoformat()
                and record["holiday_type"] == "TRADING_HOLIDAY" and record["open_exchanges"] == []
                and isinstance(closed, list) and {"NSE", "NFO", "BSE", "BFO"} <= set(closed))
    except Exception:
        return False


def import_backlog(receipts, today):
    """Unverified dates outside the rolling scan, independent of native minute gaps."""
    pending = []
    day = FIRST_SESSION
    while day <= today - timedelta(days=SCAN_DAYS):
        row = receipts.get(day.isoformat(), {})
        if row.get("retryOn") or (not row.get("exchangeClosed") and (
                not row.get("digest") or row.get("missing") or row.get("pendingDailyClose"))):
            pending.append(day)
        day += timedelta(days=1)
    return pending


def latest_session(now, calendar=sessions):
    """Give the normal archive schedule a head start, including on late special sessions."""
    for offset in range(7):
        day = now.date() - timedelta(days=offset)
        windows = calendar(day)
        ends = [end for periods in windows.values() for _, end in periods]
        if not ends:
            continue
        ready = max(datetime.combine(day, time(16, 30), IST), max(ends) + timedelta(minutes=30))
        if now >= ready + timedelta(minutes=45):
            symbols = {s for group in GROUPS.values() for s in group
                       if windows["BFO" if s == "SENSEX" else "NFO"]}
            return day, ready, symbols
        # Do not dispatch yesterday's work while today's regular import is due.
        if now >= ready:
            break
    return None


def recent(runs, cutoff):
    return any(r["status"] != "completed" or datetime.fromisoformat(r["updated_at"]) >= cutoff
               for r in runs)


def dated_marker(day):
    """Only the marked 18 December and later passes exclude same-day settlement."""
    return "history-v5" if day >= "2026-12-18" else "history-v4"


def pass_name(day, sources, historical):
    """Identify a completed pass by session, collector inventories and API phase."""
    digest = sha256(json.dumps(sources, sort_keys=True).encode()).hexdigest()[:20]
    # Earlier history receipts could be issued for an unpublished day.
    phase = "history-v3" if historical else "intraday"
    if day >= "2026-12-18":
        phase = dated_marker(day) if historical else "intraday-v4"
    return f"upstox-checked-{day}-{digest}-{phase}"


def receipt_run(name, runs):
    trusted = {r["id"] for r in runs if r["status"] == "completed" and r.get("conclusion") == "success"}
    return max((a["workflow_run"]["id"] for a in api(f"actions/artifacts?name={name}")["artifacts"]
                if not a["expired"] and a["workflow_run"]["id"] in trusted), default=None)


def has_receipt(name, runs):
    return receipt_run(name, runs) is not None


def decide(now, read_receipt, list_runs, calendar=sessions, checked=has_receipt):
    calendar, read_receipt, list_runs = cache(calendar), cache(read_receipt), cache(list_runs)
    session = latest_session(now, calendar)
    if not session:
        return None
    day, _, expected = session
    # A later close or a second segment can extend beyond the regular pause.
    # The dated exchange clock wins over the wall-clock recovery window.
    if day != now.date() and any(start - timedelta(minutes=30) <= now < end + timedelta(minutes=30)
                                 for periods in calendar(now.date()).values() for start, end in periods):
        return None
    action = session_action(now, day, expected, read_receipt, list_runs, checked, calendar=calendar)
    # A holiday or a midnight rollover must not strand the previous trading
    # session. Prefer the latest session and consider only one earlier receipt.
    # Reuse the two cached imports. No new poller or open-ended calendar scan.
    if action or day <= PROOF_FROM or time(8, 30) <= now.time() < time(16, 30):
        return action
    lower = max(PROOF_FROM, day - timedelta(days=SCAN_DAYS))
    candidates = {key for group in GROUPS for key, row in read_receipt(group).items()
                  if lower.isoformat() <= key < day.isoformat() and row.get("digest")}
    if not candidates:
        return None
    previous = date.fromisoformat(max(candidates))
    if history_deferred(previous, now) or not any(
            record.get("missingNativeRanges") for group in GROUPS
            for record in read_receipt(group).get(previous.isoformat(), {}).get("coverage", {}).values()):
        return None
    hours = calendar(previous)
    prior = {s for symbols in GROUPS.values() for s in symbols
             if hours["BFO" if s == "SENSEX" else "NFO"]}
    if prior:
        return session_action(now, previous, prior, read_receipt, list_runs, checked, prior=True)
    return None


def covered_by_primary(day, row):
    """A complete IV cross-check can retire optional candle work, never certify it."""
    proof = row.get("ivReview") or {}
    return (day >= "2026-12-28" and type(proof.get("run")) is int and proof["run"] > 0
            and proof.get("digest") == row.get("digest") and bool(row.get("digest"))
            and not any(row.get(field) for field in ("missing", "retryOn", "pendingDailyClose"))
            and all(row.get("recoveryProof", {}).get(s, {}).get("grid")
                    for s, cov in row.get("coverage", {}).items() if cov.get("missingNativeRanges"))
            and not needs_proof(date.fromisoformat(day), row))


def session_action(now, day, expected, read_receipt, list_runs, checked, *, prior=False, calendar=None):
    key = day.isoformat()
    gaps = {}
    refresh = False
    for group, symbols in GROUPS.items():
        required = expected.intersection(symbols)
        if not required:
            continue
        row = read_receipt(group).get(key, {})
        coverage = row.get("coverage", {})
        if not row.get("digest") or row.get("missing") or not required.issubset(coverage):
            if prior:
                return None
            # A red run can still have saved every symbol. Trust the receipts first.
            if not recent(list_runs(ARCHIVE), now - 2 * HOUR):
                return ARCHIVE, key
            return None
        if covered_by_primary(key, row):
            continue
        refresh |= needs_proof(day, row)
        for symbol in required:
            if coverage[symbol]["missingNativeRanges"]:
                gaps[symbol] = row["digest"]

    paused = history_deferred(day, now)
    if paused and (prior or refresh or calendar is None or not holiday_candidate(day, now)):
        return None
    if not gaps or recent(list_runs(ARCHIVE), now - timedelta(minutes=20)):
        return None
    recovery = list_runs(RECOVERY)
    # A green run may have hit the instrument cap. Only a matching receipt
    # proves that every symbol in this pass was checked.
    cooldown = timedelta(minutes=5 if day == now.date() else 30)
    if recent(recovery, now - cooldown):
        return None
    if recent([r for r in recovery if r["conclusion"] != "success"], now - 2 * HOUR):
        return None
    if refresh:
        return None if recent(list_runs(ARCHIVE), now - 2 * HOUR) else (ARCHIVE, key)
    if recovery:
        if checked(pass_name(key, gaps, True), recovery) or checked(pass_name(key, gaps, True) + "-archived", recovery):
            return None
        if checked(pass_name(key, gaps, day != now.date()) + "-incomplete", recovery):
            # Automated retries exhausted. Continuity still reports the gap.
            return None
        if day == now.date() and checked(pass_name(key, gaps, False), recovery):
            return None
    if paused and not confirmed_holiday(day, now, calendar):
        return None
    return RECOVERY, key


def api(path, *, raw=False):
    args = ["gh", "api", f"repos/{os.environ['GITHUB_REPOSITORY']}/{path}"]
    if raw:
        args.extend(["-H", "Accept: application/vnd.github.raw+json"])
    return json.loads(subprocess.check_output(args, timeout=40))


def receipt(group):
    return api(f"contents/{group}-imports.json?ref=backtest-session-data", raw=True)


def runs(workflow):
    return api(f"actions/workflows/{workflow}/runs?branch=master&per_page=30")["workflow_runs"]


def main():
    action = decide(datetime.now(IST), receipt, runs)
    if not action:
        print("No overdue archive or recovery to start.")
        return
    workflow, day = action
    if api(f"actions/workflows/{workflow}")["state"] != "active":
        # Only continuity.py may re-enable an inactivity suspension.
        print(f"Skipping inactive {workflow}.")
        return
    print(f"Dispatching {workflow} for {day}", flush=True)
    subprocess.run(["gh", "workflow", "run", workflow, "--ref", "master", "-f", f"day={day}"],
                   check=True, timeout=40)


if __name__ == "__main__":
    main()
