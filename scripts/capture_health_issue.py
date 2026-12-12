"""Manage the single owner-assigned GitHub incident for the capture health workflow."""

import argparse
import json
import os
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


def reconcile(repo, findings, test=False, api=gh, *, continuity=False):
    owner = repo.split("/")[0]
    marker = "<!-- volatility-lab-capture-health" + ("-test" if test else "") + " -->"
    title = "Capture health notification test" if test else "Capture or published market data needs attention"
    if continuity:
        marker = "<!-- volatility-lab-continuity -->"
        title = "Volatility Lab automation needs attention"
    collection = f"repos/{repo}/issues"
    pages = api("GET", collection + "?state=open&creator=github-actions%5Bbot%5D&per_page=100", paginate=True)
    existing = next((issue for page in pages for issue in page if "pull_request" not in issue
                     and marker in (issue.get("body") or "")), None)
    if not findings and not existing:
        return
    if findings:
        body = marker + "\n\n" + "\n".join("- " + line for line in findings)
        body += f"\n\n[Capture health workflow](https://github.com/{repo}/actions/workflows/capture-health.yml)"
        if not existing:
            existing = api("POST", collection, {"title": title, "body": body, "assignees": [owner]})
        elif existing["body"] != body or owner not in [a["login"] for a in existing["assignees"]]:
            existing = api("PATCH", collection + "/" + str(existing["number"]), {"body": body, "assignees": [owner]})
        if owner not in [a["login"] for a in existing["assignees"]]:
            raise RuntimeError("GitHub did not assign the monitoring issue to the owner")
        print(f"Owner notification issue #{existing['number']}")
    if test or not findings:
        api("PATCH", collection + "/" + str(existing["number"]), {"state": "closed", "state_reason": "completed"})
        print(f"Closed monitoring issue #{existing['number']}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--report", type=Path, required=True)
    parser.add_argument("--test-notification", action="store_true")
    parser.add_argument("--continuity", action="store_true")
    args = parser.parse_args()
    if args.test_notification:
        issues = ["The manual notification test reached the repository owner assignment step."]
    else:
        try:
            issues = json.loads(args.report.read_text(encoding="utf-8"))
            if not isinstance(issues, list) or not all(isinstance(x, str) for x in issues):
                raise ValueError
        except (OSError, ValueError):
            issues = ["The capture health workflow did not produce a readable report."]
    reconcile(os.environ["GITHUB_REPOSITORY"], issues, test=args.test_notification, continuity=args.continuity)
