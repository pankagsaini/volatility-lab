"""Start a missed post-close import or candle pass from the capture health check."""

from datetime import datetime, time, timedelta
import json
import os
import subprocess

from scripts.check_capture_health import GROUPS, IST, sessions

ARCHIVE = "session-archive.yml"
RECOVERY = "recover-archive-candles.yml"
HOUR = timedelta(hours=1)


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


def decide(now, read_receipt, list_runs, calendar=sessions):
    session = latest_session(now, calendar)
    if not session:
        return None
    day, ready, expected = session
    key = day.isoformat()
    gaps = False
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
        gaps |= any(coverage[s]["missingNativeRanges"] for s in required)

    if not gaps or recent(list_runs(ARCHIVE), now - timedelta(minutes=20)):
        return None
    # One historical pass after midnight can resolve empty same-day responses.
    # Allow the 02:47 IST scheduled archive to trigger that pass first.
    tomorrow = day + timedelta(days=1)
    cutoff = ready
    if now >= datetime.combine(tomorrow, time(3, 30), IST):
        cutoff = datetime.combine(tomorrow, time.min, IST)
    recovery = list_runs(RECOVERY)
    if recent(recovery, now - 2 * HOUR):
        return None
    if any(r["conclusion"] == "success" and datetime.fromisoformat(r["created_at"]) >= cutoff
           for r in recovery):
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
    return api(f"actions/workflows/{workflow}/runs?branch=master&per_page=20")["workflow_runs"]


def main():
    action = decide(datetime.now(IST), receipt, runs)
    if not action:
        print("No overdue archive or recovery to start.")
        return
    workflow, day = action
    print(f"Dispatching {workflow} for {day}", flush=True)
    subprocess.run(["gh", "workflow", "run", workflow, "--ref", "master", "-f", f"day={day}"],
                   check=True, timeout=40)


if __name__ == "__main__":
    main()
