"""Small, non-secret EOD receipts for the Google archive and the weekly report."""
from datetime import date, datetime, timedelta
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import subprocess

REPO = "pankagsaini/volatility-lab"
FLOW = "snapshot-recovery.yml"
SYMBOLS = {"NIFTY", "BANKNIFTY", "FINNIFTY", "MIDCPNIFTY", "SENSEX"}
START = "2026-12-28"
STAMP = re.compile(r"IV reconciliation (\d{4}-\d\d-\d\d) (\d{1,4}) (\d{1,4}) (\d{1,6}) ([a-f0-9]{32}) ([a-f0-9]{32})")


# Owner-approved notification exceptions (#351 and #367). Each date binds
# all ten immutable files and every finding. Any change must alert again.
_ACCEPTED = {
    "2026-12-28": "36af98ac5b83fdd59caa8b6690df14584100355250aea5fda5c475141ef4fcfa",
    "2026-12-29": "b0150e2bf0efdf5a4e79673923d5973e6b8897152027bbc941671117d933a763",
}


def accepted_incident(report):
    """Match notifications only. Never issue a complete IV or recovery receipt."""
    day = report.get("day")
    rows = report.get("indices", {})
    findings = report.get("findings")
    if (day not in _ACCEPTED or report.get("source") != "cloudflare" or report.get("through") is not None
            or set(rows) != SYMBOLS or set(report.get("primaryMarks", {})) != SYMBOLS
            or not findings or not all(isinstance(line, str) and line.startswith(day + " ")
                                       and line.isprintable() for line in findings)):
        return False
    packs = []
    for symbol, row in rows.items():
        for key, label in (("verifiedArchive", "verified"), ("primaryPack", "desk")):
            name = row.get(key)
            if not isinstance(name, str) or not re.fullmatch(rf"{day}-{symbol}-{label}-[a-f0-9]{{64}}\.json\.gz", name):
                return False
            packs.append(name)
    stamp = "\n".join(sorted(packs) + sorted(findings))
    return sha256(stamp.encode()).hexdigest() == _ACCEPTED[day]


def inventory(day, group, files):
    if not files:
        return None
    pairs = sorted((row["name"], int(row["size"]), row["md5Checksum"]) for row in files)
    return sha256(json.dumps([day, group, pairs], separators=(",", ":")).encode()).hexdigest()[:32]


def evidence(report):
    """Only after all five immutable packs and the dated report were read back."""
    day, indices = report["day"], report["indices"]
    if (day < START or report.get("source") != "cloudflare" or report.get("through") is not None
            or report.get("findings") != [] or set(indices) != SYMBOLS
            or set(report.get("primaryMarks", {})) != SYMBOLS):
        return None
    hashes = report.get("inventory", {})
    if not all(re.fullmatch("[a-f0-9]{32}", hashes.get(k) or "") for k in ("primary", "secondary")):
        return None
    total = complete = fallback = 0
    for sym, row in indices.items():
        expected, full, count = (row.get(k) for k in ("expectedMinutes", "completeSnapshotMinutes", "googleFallbackChains"))
        if (any(type(i) is not int for i in (expected, full, count))
                or not 0 < full <= expected <= 1440 or count < 0 or row.get("frontAvailable") != full
                or expected-full != len(report.get("recordedGaps", {}).get(sym, []))):
            return None
        for field, tag in (("verifiedArchive", "verified"), ("primaryPack", "desk")):
            if not re.fullmatch(rf"{day}-{sym}-{tag}-[a-f0-9]{{64}}\.json\.gz", row.get(field, "")):
                return None
        total += expected
        complete += full
        fallback += count
    if total - complete > 2:
        return None
    return f"IV reconciliation {day} {total} {complete} {fallback} {hashes['primary']} {hashes['secondary']}"


def recent(now, api):
    """Use successful full checks on master. Never infer a pass from an empty job."""
    rows = api(f"actions/workflows/{FLOW}/runs?branch=master&per_page=30")["workflow_runs"]
    seen, result = set(), {}
    for run in sorted(rows, key=lambda r: r["id"], reverse=True):
        started = datetime.fromisoformat(run["created_at"]).astimezone(now.tzinfo)
        target = started.date() - timedelta(days=int(started.hour < 8))
        title = run["display_title"]
        if title.startswith("Full snapshot "):
            target = date.fromisoformat(title.split()[-1])
        elif title != "Full snapshot":
            continue
        day = target.isoformat()
        if day in seen or day < START or not 0 <= (now.date()-target).days < 7:
            continue
        seen.add(day)
        if (run["head_branch"] != "master" or run["path"] != ".github/workflows/" + FLOW
                or run["event"] not in ("schedule", "workflow_dispatch")
                or run["status"] != "completed" or run["conclusion"] != "success"
                or run["head_repository"]["full_name"] != REPO or type(run["id"]) is not int):
            continue
        jobs = api(f"actions/runs/{run['id']}/jobs")["jobs"]
        if {j["name"] for j in jobs if j["conclusion"] == "success"} != {"recover", "notify"}:
            continue
        marks = [m for job in jobs if job["name"] == "notify" for step in job["steps"]
                 if step["conclusion"] == "success" and (m := STAMP.fullmatch(step["name"]))]
        if len(marks) != 1 or marks[0][1] != day:
            continue
        match = marks[0]
        total, full, fallback = map(int, match.group(2, 3, 4))
        if 0 < full <= total <= 7200 and total-full <= 2:
            result[day] = dict(run=run["id"], expected=total, full=full, fallback=fallback,
                               primary=match[5], secondary=match[6])
    return result


def main():
    from scripts.check_capture_health import IST

    def api(route):
        return json.loads(subprocess.check_output(["gh", "api", f"repos/{REPO}/{route}"], timeout=20))
    try:
        rows = recent(datetime.now(IST), api)
    except Exception:
        print("::warning::EOD evidence unavailable. Retaining all native gap checks.")
        rows = {}
    Path(os.environ["RUNNER_TEMP"], "verified-eod.json").write_text(json.dumps(rows), encoding="utf8")


if __name__ == "__main__":
    main()
