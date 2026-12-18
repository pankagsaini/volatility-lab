"""Start a missed post-close import or candle pass from the capture health check."""

from datetime import date, datetime, time, timedelta
from hashlib import sha256
import json
import os
import subprocess

from scripts.check_capture_health import GROUPS, IST, sessions

ARCHIVE = "session-archive.yml"
RECOVERY = "recover-archive-candles.yml"
HOUR = timedelta(hours=1)
FIRST_SESSION = date(2026, 12, 4)  # Last session in the five-index manual archive.
SCAN_DAYS = 7


def history_start(day):
    """Earliest historical attempt, not evidence that the broker has published."""
    return datetime.combine(day + timedelta(days=1), time(7, 15), IST)


def history_deferred(day, now):
    """Keep the same-day intraday route and reserve the live session for IV."""
    return day != now.date() and (now < history_start(day) or time(8, 30) <= now.time() < time(16, 30))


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


def pass_name(day, sources, historical):
    """Identify a completed pass by session, collector inventories and API phase."""
    digest = sha256(json.dumps(sources, sort_keys=True).encode()).hexdigest()[:20]
    # Earlier history receipts could be issued for an unpublished day.
    phase = "history-v3" if historical else "intraday"
    if day >= "2026-12-18":
        phase = "history-v4" if historical else "intraday-v4"
    return f"upstox-checked-{day}-{digest}-{phase}"


def has_receipt(name, runs):
    trusted = {r["id"] for r in runs if r["status"] == "completed" and r.get("conclusion") == "success"}
    return any(not a["expired"] and a["workflow_run"]["id"] in trusted
               for a in api(f"actions/artifacts?name={name}")["artifacts"])


def decide(now, read_receipt, list_runs, calendar=sessions, checked=has_receipt):
    session = latest_session(now, calendar)
    if not session:
        return None
    day, _, expected = session
    key = day.isoformat()
    gaps = {}
    for group, symbols in GROUPS.items():
        required = expected.intersection(symbols)
        if not required:
            continue
        row = read_receipt(group).get(key, {})
        coverage = row.get("coverage", {})
        if not row.get("digest") or row.get("missing") or not required.issubset(coverage):
            # A red run can still have saved every symbol. Trust the receipts first.
            if not recent(list_runs(ARCHIVE), now - 2 * HOUR):
                return ARCHIVE, key
            return None
        for symbol in required:
            if coverage[symbol]["missingNativeRanges"]:
                gaps[symbol] = row["digest"]

    if not gaps or history_deferred(day, now) or recent(list_runs(ARCHIVE), now - timedelta(minutes=20)):
        return None
    recovery = list_runs(RECOVERY)
    # A green run may have hit the instrument cap. Only a matching receipt
    # proves that every symbol in this pass was checked.
    cooldown = timedelta(minutes=5 if day == now.date() else 30)
    if recent(recovery, now - cooldown):
        return None
    if recent([r for r in recovery if r["conclusion"] != "success"], now - 2 * HOUR):
        return None
    if recovery:
        if checked(pass_name(key, gaps, True), recovery):
            return None
        if checked(pass_name(key, gaps, day != now.date()) + "-incomplete", recovery):
            # Automated retries exhausted. Continuity still reports the gap.
            return None
        if day == now.date() and checked(pass_name(key, gaps, False), recovery):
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
