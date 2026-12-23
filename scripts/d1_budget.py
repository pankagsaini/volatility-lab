"""Independent D1 quota watch. Uses Analytics, never a D1 SQL endpoint."""
from datetime import UTC, datetime
import os
import re
import sys

from .retention_client import API, count, request
from .retention_usage import _D1

LIMITS = {"reads": 5_000_000, "writes": 100_000}
LEVELS = (50, 70, 85, 100)
MARK = "<!-- vl-d1-budget -->"
REPO = "pankagsaini/volatility-lab"


def measure(now, send=request):
    account = os.environ["VL_D1_ACCOUNT_ID"].strip()
    token = os.environ["VL_D1_READ_TOKEN"].strip()
    if not re.fullmatch("[a-f0-9]{32}", account) or not token or not now.tzinfo:
        raise ValueError("Missing read-only setup")
    end = now.astimezone(UTC).replace(microsecond=0)
    day = end.date().isoformat()
    start = day + "T00:00:00Z"
    until = end.strftime("%Y-%m-%dT%H:%M:%SZ")
    if start >= until:
        raise ValueError("No elapsed window")
    variables = dict(acct=account, start=start, end=until)
    response = send(API + "/graphql", token, dict(query=_D1, variables=variables))
    if response.get("errors") not in (None, []):
        raise ValueError("Incomplete analytics")
    account_row, = response["data"]["viewer"]["accounts"]
    row, = account_row["d1AnalyticsAdaptiveGroups"]
    if row["dimensions"]["date"] != day:
        raise ValueError("Incorrect analytics day")
    totals = row["sum"]
    return dict(reads=count(totals["rowsRead"]), writes=count(totals["rowsWritten"]))


def levels(measured):
    return {k: max((n for n in LEVELS if count(measured[k])*100 >= n*limit), default=0)
            for k, limit in LIMITS.items()}


def reconcile(api, day, measured, *, now=None):
    base = "repos/" + REPO + "/issues"
    pages = api("GET", base + "?creator=github-actions%5Bbot%5D&state=open&per_page=100", paginate=True)
    current = next((i for page in pages for i in page if "pull_request" not in i
                    and (i.get("body") or "").startswith(MARK)), None)
    prior = (current or {}).get("body", "")
    if measured is None:
        # An outage is never evidence that quota recovered.
        body = prior or MARK
        if "Analytics unavailable" not in body:
            body += "\n\nAnalytics unavailable. Quota and recovery remain unverified."
    else:
        active = levels(measured)
        # Keep warnings while capture is exposed. A first 50% crossing late
        # in the UTC day is routine. Never drop an existing incident, a 70%
        # warning or an analytics failure because a clock passed a threshold.
        if (now is not None and not current and now.astimezone(UTC).hour >= 17
                and max(active.values()) == 50):
            print("After-close D1 usage below 70 percent. Recorded in the job log.")
            return
        if not any(active.values()):
            if current:
                api("PATCH", base + "/" + str(current["number"]), {"state": "closed"})
            return
        messages = [f"D1 {k} reached {n}% of the daily allowance." for k, n in active.items() if n]
        body = MARK + "\n\n" + day + " UTC\n\n" + "\n".join(messages)
        body += "\n\nCheck the top queries and archive progress. Protect live capture. Reset is at 05:30 IST."
    if not current:
        api("POST", base, {"title": "D1 daily budget needs attention", "body": body,
                           "assignees": [REPO.split("/")[0]]})
    elif body != prior:
        path = base + "/" + str(current["number"])
        api("PATCH", path, {"body": body})
        if measured is not None and any(line not in prior for line in messages):
            api("POST", path + "/comments", {"body": day + " UTC\n\n" + "\n".join(messages)})


def main():
    now = datetime.now(UTC)
    try:
        usage = measure(now)
    except Exception:
        usage = None
    if sys.argv[1:] == ["watch"]:
        from .capture_health_issue import gh
        if os.environ.get("GITHUB_REPOSITORY") != REPO or os.environ.get("GITHUB_REF") != "refs/heads/master":
            raise SystemExit("Unexpected watch target")
        reconcile(gh, now.date().isoformat(), usage, now=now)
        if usage is None:
            raise SystemExit("Unable to verify current D1 usage")
        print("Current UTC usage levels", levels(usage))
    elif sys.argv[1:] == ["reserve"]:
        if usage is None or max(levels(usage).values()) >= 85:
            raise SystemExit("D1 capacity unverified or at the reserve. Defer optional reads.")
        print("D1 reserve verified")
    else:
        raise SystemExit("Expected watch or reserve")


if __name__ == "__main__":
    main()
