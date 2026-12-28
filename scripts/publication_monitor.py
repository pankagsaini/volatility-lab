"""Confirm loss of the six public GitHub reads separately from live capture."""
from http.client import IncompleteRead
import json
import os
from pathlib import Path
import re
import subprocess
import time
from urllib.error import HTTPError

REPO = "pankagsaini/volatility-lab"
PUBLIC = ("latest-snapshot.json", "secondary-latest-snapshot.json", "live_state.json",
          "index-research.json", "eod-chains.json")
CALENDAR = "exchange-calendar.json"
INTERRUPTED = "Confirm interrupted publication reads"
CLEAR = "Resolve recovered publication reads"
ALERT = "Consecutive public file checks could not verify the published data. Check the health run logs."
RETRYABLE = {408, 429, 500, 502, 503, 504}


class Unavailable(Exception):
    """Only a bounded, allowlisted GitHub read can enter the confirmation path."""


def diagnostic(exc):
    # Never copy server text, response bodies, URL parameters or headers to issues.
    if isinstance(exc, HTTPError) and type(exc.code) is int and 100 <= exc.code <= 599:
        return f"HTTP {exc.code}"
    return type(exc).__name__


def contents(name):
    # Official CLI handles authentication. No token on the command line, raw
    # host, fallback URL from a response, or other service. Never fetch master.
    if name not in (*PUBLIC, CALENDAR):
        raise ValueError("Unknown publication")
    result = subprocess.run(
        ["gh", "api", f"repos/{REPO}/contents/{name}?ref=public-site",
         "-H", "Accept: application/vnd.github.raw+json"],
        timeout=20, capture_output=True)
    if result.returncode:
        code = re.search(rb"\(HTTP ([1-5]\d\d)\)", result.stderr)
        if code:
            raise HTTPError("", int(code[1]), "Contents API", {}, None)
        raise OSError("Contents API unavailable")
    if len(result.stdout) > 32_000_000:
        raise ValueError("Oversized publication")
    obj = json.loads(result.stdout)
    if not isinstance(obj, dict):
        raise ValueError("Invalid publication")
    return obj


def read(name, raw):
    """At most two raw reads and one API read of the same branch. Never retry invalid data."""
    if name not in (*PUBLIC, CALENDAR):
        raise ValueError("Unknown publication")
    throttled = False
    for attempt, delay in enumerate((0, 2, 5)):
        if throttled and attempt == 1:
            continue  # No second raw request to a host that asked us to back off.
        if delay:
            time.sleep(delay)
        alternate = attempt == 2 and bool(os.environ.get("GH_TOKEN"))
        try:
            return contents(name) if alternate else raw()
        except (OSError, EOFError, IncompleteRead, subprocess.TimeoutExpired) as exc:
            print(f"{name} {'contents' if alternate else 'raw'} attempt {attempt+1}: {diagnostic(exc)}")
            if isinstance(exc, HTTPError):
                throttled = exc.code == 429 or (exc.code == 403 and
                                                (exc.headers or {}).get("X-RateLimit-Remaining") == "0")
                if not throttled and exc.code not in RETRYABLE:
                    raise
                if throttled and not os.environ.get("GH_TOKEN"):
                    break
    raise Unavailable(name)


def defer(exc):
    # Only the hosted job has a serialized second observation. Local and
    # independent callers still fail immediately if verification is incomplete.
    if not isinstance(exc, Unavailable) or os.getenv("GROUP_PUBLIC_READS") != "true":
        return False
    with Path(os.environ["GITHUB_OUTPUT"]).open("a", encoding="utf-8") as fp:
        print("publication_interrupted=true", file=fp)
    print("Public file verification pending. The next independent health check will confirm it.")
    return True


def previous_interrupted(api, run_id):
    """Use the existing serialized workflow's durable step receipts. No cache or new writer."""
    root = f"repos/{REPO}/actions"
    runs = api("GET", root + "/workflows/capture-health.yml/runs?branch=master&per_page=15")["workflow_runs"]
    prior = [r for r in runs if r["id"] < run_id and r["status"] == "completed"
             and r["head_branch"] == "master" and r["head_repository"]["full_name"] == REPO
             and r["path"] == ".github/workflows/capture-health.yml" and r["conclusion"] != "skipped"]
    # A canceled or notification-only run did not measure publication. Look back
    # at most three runs. Missing proof must not silently reset a failure streak.
    for row in sorted(prior, key=lambda r: r["id"], reverse=True)[:3]:
        jobs = api("GET", root + f"/runs/{row['id']}/attempts/1/jobs")["jobs"]
        for job in jobs:
            if job["name"] != "inspect":
                continue
            steps = {s["name"]: s["conclusion"] for s in job["steps"]}
            if steps.get(INTERRUPTED) in ("success", "failure"):
                return True
            if steps.get(CLEAR) == "success":
                return False
            # Before rollout, unreadable files always failed one of these steps.
            if (CLEAR not in steps and INTERRUPTED not in steps
                    and steps.get("Check live collectors and published data") == "success"
                    and steps.get("Verify checkpoints and repair overdue workflows") == "success"):
                return False
    return None


def reconcile_reads(interrupted, api, run_id):
    from scripts.capture_health_issue import reconcile
    findings = []
    if interrupted:
        try:
            previous = previous_interrupted(api, run_id)
        except (LookupError, ValueError, TypeError, OSError, subprocess.SubprocessError):
            previous = None
        if previous is False:
            print("First interrupted check. Keep any open incident until both checks recover.")
            return
        findings.append(ALERT if previous else
                        "Public file verification interrupted and previous health evidence unavailable.")
    reconcile(REPO, findings, api=api, publication=True)


if __name__ == "__main__":
    import sys
    from scripts.capture_health_issue import gh
    if (os.environ["GITHUB_REPOSITORY"] != REPO or os.environ["GITHUB_REF"] != "refs/heads/master"
            or sys.argv[1:] not in (["interrupted"], ["clear"])):
        raise SystemExit("Unexpected publication check")
    reconcile_reads(sys.argv[1] == "interrupted", gh, int(os.environ["GITHUB_RUN_ID"]))
