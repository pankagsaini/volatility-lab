"""Manage the single owner-assigned GitHub incident for the capture health workflow."""

import argparse
from datetime import date, datetime, timedelta, timezone
import json
import os
import re
import subprocess
from pathlib import Path


def gh(method, endpoint, data=None, paginate=False):
    args = ["gh", "api", "--method", method, endpoint]
    if paginate:
        args.extend(["--paginate", "--slurp"])
    if data is not None:
        args.extend(["--input", "-"])
    result = subprocess.run(args, input=json.dumps(data) if data is not None else None,
                            capture_output=True, text=True, check=True, timeout=90)
    return json.loads(result.stdout)


def retain_candle_findings(repo, body, findings, evidence, api):
    """An empty new session, a progress marker or a clear retry backlog settles no old date."""
    kept = list(findings)
    # Bound this optional GitHub lookup independently of the number of old
    # incidents. No broker, Drive, D1 or workflow request is made here.
    checks = 2
    for line in body.splitlines():
        match = re.match(r"^- (\d{4}-\d\d-\d\d) historical (?:recovery incomplete |candle check is overdue|candle recovery pending|candles pending)", line)
        if not match:
            continue
        day = match[1]
        if any(f.startswith(day+" historical ") for f in findings):
            continue
        name = evidence.get("candidates", {}).get(day, "")
        previous = re.search(r"/actions/runs/(\d+)\)", line)
        trusted = {i for i in evidence.get("runs", []) if type(i) is int and (not previous or i > int(previous[1]))}
        if checks and trusted and re.fullmatch("upstox-checked-"+day+r"-[0-9a-f]{20}-history-v[345]", name):
            checks -= 1
            # Both outcomes can retire the alert. Only the unsuffixed one
            # certifies full history. Neither can hide a newer incomplete run.
            def latest(suffix):
                expected = name + suffix
                receipt = api("GET", f"repos/{repo}/actions/artifacts?name={expected}")
                return max((a["workflow_run"]["id"] for a in receipt["artifacts"]
                            if a["name"] == expected and not a["expired"]
                            and a["workflow_run"]["id"] in trusted), default=0)
            if max(latest(""), latest("-archived")) > max(latest("-incomplete"), latest("-progress")):
                continue
        kept.append(line[2:])
    return kept


def recent_capture(collection, marker, title, body, api, now):
    """Reuse a resolved, identical feed incident on the same IST day only."""
    today = now.astimezone(timezone(timedelta(hours=5, minutes=30))).date()
    # One page only, and only when we already have an actionable incident.
    # A lookup failure must never prevent a new alert from being raised.
    try:
        rows = api("GET", collection + "?state=closed&creator=github-actions%5Bbot%5D"
                   "&sort=updated&direction=desc&per_page=30")
        for item in rows:
            if (item.get("state") != "closed" or item.get("state_reason") != "completed"
                    or "pull_request" in item or item.get("locked") or item.get("title") != title
                    or item.get("user", {}).get("login") != "github-actions[bot]"
                    or not body.startswith(marker) or item.get("body") != body):
                continue
            closed = datetime.fromisoformat(item["closed_at"])
            if (closed.tzinfo and closed <= now
                    and closed.astimezone(timezone(timedelta(hours=5, minutes=30))).date() == today):
                return item["number"]
    except (subprocess.SubprocessError, OSError, ValueError, KeyError, TypeError, AttributeError):
        print("::warning::Unable to verify prior incident. Preserving new notification.")
    return None


def reconcile(repo, findings, test=False, api=gh, *, continuity=False, incomplete=False, recovery=False, day=None,
              targeted=False, candles=None, publication=False, keep_unverified=False):
    owner = repo.split("/")[0]
    marker = "<!-- volatility-lab-capture-health" + ("-test" if test else "") + " -->"
    title = "Capture health notification test" if test else "Capture or published market data needs attention"
    if continuity:
        marker = "<!-- volatility-lab-continuity -->"
        title = "Volatility Lab automation needs attention"
    if publication:
        marker = "<!-- volatility-lab-publication-read -->"
        title = "Repeated failures verifying the public Lab files"
    if recovery:
        marker = "<!-- volatility-lab-eod-recovery -->"
        title = "End-of-day option snapshots need attention"
    collection = f"repos/{repo}/issues"
    pages = api("GET", collection + "?state=open&creator=github-actions%5Bbot%5D&per_page=100", paginate=True)
    existing = next((issue for page in pages for issue in page if "pull_request" not in issue
                     and marker in (issue.get("body") or "")), None)
    # A failed file read is not evidence that an older data alert cleared.
    # Do not withhold simultaneous live findings.
    if keep_unverified and existing and not incomplete:
        if not findings:
            return
        prior = [line[2:] for line in existing["body"].splitlines() if line.startswith("- ")]
        findings = list(dict.fromkeys([*findings, *prior]))
    if continuity and existing and not incomplete:
        findings = retain_candle_findings(repo, existing["body"], findings, candles or {}, api)
    if recovery and day and existing and not incomplete and targeted:
        # A historical recheck can settle its own date only. Keep any other
        # current operational warning, including those without a date.
        prior = [line[2:] for line in existing["body"].splitlines()
                 if line.startswith("- ") and not line.startswith(f"- {day} ")]
        findings = list(dict.fromkeys([*findings, *prior]))
    elif recovery and day and existing and not incomplete:
        # A healthy later session cannot resolve an earlier missing observation.
        # Keep a bounded per-date pointer until that same date is rechecked.
        previous = {m for m in re.findall(r"(?m)^- (\d{4}-\d\d-\d\d) ", existing["body"]) if m != day}
        findings = [*findings, *(d+" unresolved archive evidence. Review the dated recovery report."
                                  for d in sorted(previous))]
    if incomplete:
        # A failed check cannot establish recovery. Keep outstanding alerts until
        # a complete report can replace them, even if this report is empty.
        prior = [line[2:] for line in (existing or {}).get("body", "").splitlines() if line.startswith("- ")]
        findings = list(dict.fromkeys(["Monitoring incomplete. Check the failed workflow steps.", *findings, *prior]))
    if not findings and not existing:
        return
    if findings:
        body = marker + "\n\n" + "\n".join("- " + line for line in findings)
        workflow = "snapshot-recovery" if recovery else "capture-health"
        body += f"\n\n[Capture health workflow](https://github.com/{repo}/actions/workflows/{workflow}.yml)"
        if not existing:
            repeat = None
            if (not (test or continuity or publication or recovery or incomplete)
                    and all(line.startswith("Cloudflare public feed failed for ") for line in findings)):
                repeat = recent_capture(collection, marker, title, body, api, datetime.now(timezone.utc))
            if repeat:
                existing = api("PATCH", f"{collection}/{repeat}", {"state": "open", "assignees": [owner]})
            else:
                existing = api("POST", collection, {"title": title, "body": body, "assignees": [owner]})
        elif existing["body"] != body or owner not in [a["login"] for a in existing["assignees"]]:
            # Editing an existing body alone may not alert the assignee. Escalate
            # each newly affected group or date once, without copying report text.
            def urgent(text):
                groups = set(re.findall(r"(?m)^- Urgent · Cloudflare public feed failed for (primary|secondary) ", text))
                dates = set(re.findall(r"(?m)^- (\d{4}-\d\d-\d\d) (?:NIFTY|BANKNIFTY|SENSEX|FINNIFTY|MIDCPNIFTY) incomplete evidence\. Front IV ", text))
                return groups | dates
            if (repo == "pankagsaini/volatility-lab" and not incomplete and
                    urgent(body) - urgent(existing["body"])):
                notice = f"@{owner} New unresolved IV coverage or a simultaneous feed and backup warning. Review this incident now."
                posted = api("POST", f"{collection}/{existing['number']}/comments", {"body": notice})
                if posted.get("body") != notice:
                    raise RuntimeError("Could not verify incident escalation")
            existing = api("PATCH", collection + "/" + str(existing["number"]), {"body": body, "assignees": [owner]})
        if owner not in [a["login"] for a in existing["assignees"]]:
            raise RuntimeError("GitHub did not assign the monitoring issue to the owner")
        if existing["state"] != "open" or existing["body"] != body:
            raise RuntimeError("GitHub did not retain the monitoring incident")
        if not test:
            print(f"::warning::Check owner issue #{existing['number']} for {len(findings)} outstanding findings.")
    if test or not findings:
        closed = api("PATCH", collection + "/" + str(existing["number"]), {"state": "closed", "state_reason": "completed"})
        if closed["state"] != "closed":
            raise RuntimeError("GitHub did not close the monitoring incident")
        print(f"Closed monitoring issue #{existing['number']}")


def main(argv=None, *, api=gh):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--report", type=Path, required=True)
    parser.add_argument("--test-notification", action="store_true")
    parser.add_argument("--continuity", action="store_true")
    parser.add_argument("--recovery", action="store_true")
    args = parser.parse_args(argv)
    incomplete = False
    if args.test_notification:
        issues = ["The manual notification test reached the repository owner assignment step."]
    else:
        incomplete = os.environ.get("CHECK_OUTCOME", "success") != "success"
        try:
            issues = json.loads(args.report.read_text(encoding="utf-8"))
            if not isinstance(issues, list) or not all(isinstance(x, str) and x.strip() for x in issues):
                raise ValueError
        except (OSError, ValueError):
            issues = ["The capture health workflow did not produce a readable report."]
            incomplete = True
    day = os.environ.get("RECOVERY_DAY") if args.recovery else None
    requested = os.environ.get("REQUESTED_RECOVERY_DAY") if args.recovery else None
    if requested and day != requested:
        incomplete = True
        issues.append("No matching dated snapshot report was verified.")
    if args.recovery and not incomplete:
        # Losing a day or a gap receipt during the inter-job handoff cannot
        # turn a broken check into a healthy empty report.
        repeated = os.environ.get("RECHECKED_GAP_DAY")
        try:
            if not day or date.fromisoformat(day).isoformat() != day:
                raise ValueError
        except ValueError:
            incomplete = True
            issues.append("No valid dated recovery receipt was supplied.")
        if repeated and (repeated != day or not any(" incomplete evidence. Front IV " in x for x in issues)):
            incomplete = True
            issues.append("The repeated gap receipt could not be matched to its report.")
    gaps = [line for line in issues if args.recovery and " incomplete evidence. Front IV " in line]
    if gaps:
        # A processed day with missing observations must keep the owner issue.
        # Incomplete or inconsistent processing still fails the workflow.
        try:
            if (not day or date.fromisoformat(day).isoformat() != day
                    or os.environ.get("RECHECKED_GAP_DAY", "") not in ("", day)):
                raise ValueError
            for line in gaps:
                m = re.fullmatch(re.escape(day) + r" (?:NIFTY|BANKNIFTY|SENSEX|FINNIFTY|MIDCPNIFTY) "
                                 r"incomplete evidence\. Front IV ([0-9]+)/([0-9]+), "
                                 r"complete ([0-9]+)/([0-9]+)\. Keep gaps excluded\.", line)
                if not m:
                    raise ValueError
                front, expected, full, hours = map(int, m.groups())
                if not (0 <= full <= front <= expected == hours <= 1440 and full < expected):
                    raise ValueError
        except ValueError:
            incomplete = True
    candles = None
    if args.continuity and not incomplete:
        handoff = args.report.with_suffix(".candles.json")
        if handoff.exists():
            candles = json.loads(handoff.read_bytes())
    reconcile(os.environ["GITHUB_REPOSITORY"], issues, test=args.test_notification,
              continuity=args.continuity, incomplete=incomplete, api=api, recovery=args.recovery, day=day,
              targeted=bool(requested), candles=candles,
              keep_unverified=os.environ.get("KEEP_UNVERIFIED") == "true")
    if gaps and not incomplete and day and day == os.environ.get("RECHECKED_GAP_DAY"):
        print("::warning::Repeated gaps confirmed against identical archives. Owner incident remains open.")
        return 0
    if gaps and not incomplete:
        print("::warning::Archive processed with missing market evidence. Owner incident remains open.")
    return int(incomplete)


if __name__ == "__main__":
    raise SystemExit(main())
