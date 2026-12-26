"""One dated owner decision from existing GitHub evidence. No provider credentials."""
from datetime import date, datetime, timedelta
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import subprocess
from tempfile import TemporaryDirectory

from urllib.request import Request, build_opener

from scripts import archive_watchdog as watch, retention_audit as audit
from scripts.retention_client import RejectRedirect
from scripts.capture_health_issue import gh
from scripts.check_capture_health import GROUPS, IST, timestamp
from scripts.weekly_health import BOT, INCIDENTS, REPO

# Sealed 21 December offline replay. Temporary rows, protected rows and IV rows.
EXPECTED = {"NIFTY": (1800, 136, 260), "BANKNIFTY": (1614, 7, 780),
            "SENSEX": (4138, 20, 782), "FINNIFTY": (1622, 15, 780),
            "MIDCPNIFTY": (1618, 5, 782)}
TARGET = date(2026, 12, 21)
DAY = "2026-12-28"
MARK = "<!-- vl-freeze-20261228 -->"
BASE = "repos/" + REPO
SYMBOLS = set(EXPECTED)
ALL_PASSED = "-".join(["success"] * 6)
READY = "Ready for a one-year feature freeze"
HOLD = "Hold the one-year freeze"
REVOKED = "<!-- review-final-superseded -->"
DELIVERY = "The latest due Pages build and both served releases are not yet confirmed. Check publication and mirror sync."


def require(value):
    if not value:
        raise ValueError("Incomplete evidence")


def window(now):
    stamp = now.astimezone(IST).strftime("%Y-%m-%d %H%M")
    if "2026-12-27 0835" <= stamp < "2026-12-27 1100":
        return "cleanup"
    if "2026-12-28 2300" <= stamp < "2026-12-29 0000":
        return "final"
    if "2026-12-29 0615" <= stamp < "2026-12-29 0815":
        return "missed"
    # Existing health cadence after the 09:09 and 10:47 mirror catch-ups.
    if "2026-12-29 0909" <= stamp < "2026-12-29 1215":
        return "delivery"
    return None


def storage_check(before, after):
    prior = before["run"]
    require(type(prior) is int and prior > 0 and prior == after["baselineRun"] and prior != after["run"])
    for report, phase, cron in ((before, "before", audit.BEFORE), (after, "after", audit.AFTER)):
        require(report["schema"] == 1 and report["phase"] == phase and report["target"] == str(TARGET))
        require(report["protectedContent"] == "row-sha256-v1" and report["alerts"] == [])
        require(set(report["indices"]) == SYMBOLS)
        start, end = (timestamp(report[k]) for k in ("started", "finished"))
        require(start <= end and all(audit.plan(t, cron) == (phase, TARGET) for t in (start, end)))
        probe = report["probe"]
        require(0 < audit.count(probe["rowsRead"]) <= 50_000 and 0 < audit.count(probe["queries"]) <= 80
                and audit.count(probe["rowsWritten"]) == 0)
        sizes = report["storage"]
        require(0 < sizes["largestBytes"] < 400_000_000 and 0 < sizes["allocatedBytes"] < 4_000_000_000)
    for symbol, (total, keep, iv) in EXPECTED.items():
        old, new = (r["indices"][symbol] for r in (before, after))
        require(audit.compare(old, new) == ("removed", total - keep))
        require(old["ivRows"] == iv and sum(old[k]["protected"] for k in ("chains", "books")) == keep)
        require(after["removed"][symbol] == total - keep)
    require(after.get("baselineReads") == before["probe"]["rowsRead"])
    require(after["evidence"] == audit.evidence(after) == "removal_and_usage_verified")
    m = after["usage"]
    require(0 < m["d1RowsRead"] < 4_000_000 and 0 < m["d1RowsWritten"] < 80_000
            and 0 < m["workerRequests"] < 80_000)
    cleanup = m["cleanup"]
    return (f"10,609 eligible rows removed. All 183 protected rows including payloads and 3,384 permanent IV "
            f"rows matched. Account totals for 26 December UTC were {m['d1RowsRead']:,} D1 reads, "
            f"{m['d1RowsWritten']:,} writes and {m['workerRequests']:,} Worker requests. "
            f"From 19:00 to 23:00 UTC, retention and continuity CPU p99 were "
            f"{cleanup['retentionCpuP99Us']/1000:.2f} and {cleanup['continuityCpuP99Us']/1000:.2f} ms. "
            "Neither Worker reported errors.")


def save_health(documents, now, published, folder):
    """No extra status requests. Never persist quotes, URLs or account details."""
    require(set(published) == {"NFO", "BFO"} and all(str(t.date()) == DAY for t in published.values()))
    require(str(now.date()) == DAY and now.hour >= 22)
    runtime = {}
    for group in GROUPS:
        status = documents[group+" status"]
        used = status["runtime_used_ms"]
        require(status["runtime_limit_minutes"] == 85 and type(used) is int and 0 < used < 80*60000)
        runtime[group] = used
        require(documents[group+" latest"]["day"] == DAY)
        require(documents[("secondary-" if group == "secondary" else "")+"latest-snapshot.json"]["day"] == DAY)
    forecasts = documents["live_state.json"]["forecasts"]
    research = documents["index-research.json"]["indices"]
    for symbol in SYMBOLS:
        item = forecasts[symbol] if symbol in GROUPS["primary"] else research[symbol]["forecast"]
        require(item["training_through"] == DAY and documents["eod-chains.json"]["indices"][symbol]["day"] == DAY)
    (folder/"freeze-health.json").write_text(json.dumps(dict(day=DAY, run=os.environ["GITHUB_RUN_ID"],
                                                            runtime=runtime, at=now.isoformat())))


def session_check(folder, now, receipts, text, *, closing=None):
    require(os.environ.get("FREEZE_CHECKS") == ALL_PASSED)
    for name in ("capture-health", "capture-health.pending", "continuity"):
        require(json.loads((folder/(name+".json")).read_bytes()) == [])
    if closing:
        info, checked = closing
    else:
        info = json.loads((folder/"freeze-health.json").read_bytes())
        require(info["run"] == os.environ["GITHUB_RUN_ID"])
        checked = now
    require(info["day"] == DAY and window(checked) == "final")
    require(str(timestamp(info["at"]).date()) == DAY and timedelta() <= checked-timestamp(info["at"]) < timedelta(minutes=10))
    require(text.count("## "+DAY+" IST · closed session") == 1)
    for group, symbols in GROUPS.items():
        record = receipts[group][DAY]
        require(re.fullmatch("[a-f0-9]{64}", record["digest"]) and record["files"] == 391
                and record["coverageVersion"] == 2
                and record["missing"] == [] and record["pendingDailyClose"] == [])
        require(set(record["coverage"]) == set(symbols))
        for symbol in symbols:
            row = record["coverage"][symbol]
            require(row["nativeClose"] is True and row["bookAtClose"] is True
                    and row["candleOnlyMinutes"] == row["unresolvedMinutes"] == 0)
            require(all(row[k] == 391 for k in ("nativeMinutes", "expectedMinutes", "bookMinutes")))
            require(row["missingNativeRanges"] == row["missingBookRanges"] == row["unresolvedRanges"] == [])
            # A repeated, explicitly preserved broker gap may have a green job.
            # Require actual full-session counts, plus the post-Drive-readback marker.
            counts, = re.findall(r"\|"+symbol+r"\|((?:\d+\|){9})\s*$", text, flags=re.M)
            slots, _, _, _, _, front, _, _, complete = map(int, counts[:-1].split("|"))
            require(slots == front == complete == 391)
            chain_count, = re.findall(r"\b"+symbol+r" · (\d+) D1 chains · \d+ Google fallback · ", text)
            require(int(chain_count) > 0)
    a, b = (info["runtime"][group] for group in ("primary", "secondary"))
    require(all(type(v) is int and 0 < v < 80*60000 for v in (a, b)))
    if not closing:
        print("VL_CLOSING", info["run"], checked.isoformat(), timestamp(info["at"]).isoformat(), a, b)
    return ("All 1,955 Google index-minutes, paired front IV and complete snapshots verified. "
            f"Collector counters were {a/60000:.2f} and {b/60000:.2f} minutes against the 85-minute Lab limit. "
            "These counters do not measure account-wide usage.")


def trusted(run, flow, *, events=("schedule", "workflow_dispatch")):
    require(run["path"] == ".github/workflows/"+flow and run["head_branch"] == "master"
            and run["head_repository"]["full_name"] == REPO and run["run_attempt"] == 1
            and run["event"] in events and run["conclusion"] == "success"
            and type(run["id"]) is int and run["id"] > 0)


def observation(phase):
    name = f"d1-{phase}-{TARGET}"
    response = watch.api("actions/artifacts?name="+name)
    require(response["total_count"] == len(response["artifacts"]) <= 3)
    candidates = []
    for item in response["artifacts"]:
        require(item["name"] == name and not item["expired"] and 0 < item["size_in_bytes"] <= 65536)
        run_id = item["workflow_run"]["id"]
        require(type(run_id) is int and run_id > 0)
        run = watch.api(f"actions/runs/{run_id}")
        if phase == "before" and run["conclusion"] == "failure":
            continue  # the bounded evening catch-up can replace a failed baseline
        trusted(run, "d1-retention.yml")
        require(run["id"] == run_id and (run["event"] == "schedule" or
                run["display_title"] == "D1 observation "+phase))
        candidates.append(run_id)
    selected, = candidates
    with TemporaryDirectory() as tmp:
        subprocess.run(["gh", "run", "download", str(selected), "-R", REPO, "-n", name, "-D", tmp],
                       check=True, timeout=18, capture_output=True)
        file = Path(tmp)/"report.json"
        require(not file.is_symlink() and 0 < file.stat().st_size < 65536)
        report = json.loads(file.read_bytes())
    require(report["run"] == selected)
    return report


def job_log(job):
    require(type(job) is int and job > 0)
    # Capture privately. Only numeric fields from the fixed summary can leave this process.
    args = ["gh", "api", BASE+f"/actions/jobs/{job}/logs"]
    result = subprocess.run(args, capture_output=True, timeout=15)
    if result.returncode and b"escape sequences" in result.stderr:
        result = subprocess.run([*args, "--allow-escape-sequences"], capture_output=True, timeout=15)
    require(result.returncode == 0 and 0 < len(result.stdout) <= 8_000_000)
    return result.stdout.decode("utf-8", errors="replace")


def closing_record(run_id):
    """Recheck a successful in-window review. Never backdate a new health sample."""
    run = watch.api(f"actions/runs/{run_id}")
    trusted(run, "capture-health.yml")
    require(run["id"] == run_id and run["status"] == "completed")
    jobs = watch.api(f"actions/runs/{run_id}/jobs")["jobs"]
    inspect, = [job for job in jobs if job["name"] == "inspect"]
    require(inspect["conclusion"] == "success" and any(
        s["name"] == "Review the two December freeze checks from existing evidence" and s["conclusion"] == "success"
        for s in inspect["steps"]))
    row, = re.findall(r"\bVL_CLOSING (\d+) (\S+) (\S+) (\d+) (\d+)\s*$", job_log(inspect["id"]), re.M)
    rid, checked, at, a, b = row
    require(rid == str(run_id) and timestamp(run["created_at"]) <= timestamp(at)
            <= timestamp(checked) <= timestamp(run["updated_at"]) and window(timestamp(checked)) == "final")
    return dict(day=DAY, run=rid, at=at, runtime=dict(primary=int(a), secondary=int(b))), timestamp(checked)


def public_file(url):
    """Only public, fixed HTTPS origins. Never forward the workflow token or follow redirects."""
    request = Request(url, headers={"Cache-Control": "no-cache", "User-Agent": "VolatilityLab-review"})
    with build_opener(RejectRedirect).open(request, timeout=6) as reply:
        data = reply.read(1_000_001)
        require(reply.status == 200 and 0 < len(data) <= 1_000_000)
        return data


def latest_build(now):
    # These dated reviews are all after the final evening or first morning slot.
    due = datetime.fromisoformat(DAY+"T20:30:00+05:30")
    if window(now) == "delivery":
        due = datetime.fromisoformat("2026-12-29T08:30:00+05:30")
    history = watch.runs("pages.yml")
    require(all(r["status"] == "completed" for r in history))
    run = max(history, key=lambda r: (timestamp(r["created_at"]), r["id"]))
    trusted(run, "pages.yml", events=("push", "schedule", "workflow_dispatch"))
    require(due <= timestamp(run["created_at"]) <= timestamp(run["updated_at"]) <= now)
    require(re.fullmatch("[0-9a-f]{40}", run["head_sha"]) and
            run["head_sha"] == os.environ["GITHUB_SHA"] == watch.api("git/ref/heads/master")["object"]["sha"])
    return run["id"], run["head_sha"], timestamp(run["created_at"])


def publication(now):
    build, source, started = latest_build(now)
    jobs = watch.api(f"actions/runs/{build}/jobs")["jobs"]
    independent_id = None
    for name, step in (("build", "Record published dashboard digest"),
                       ("deploy", "Verify the dashboard data served by the custom domain"),
                       ("independent", "Replace only the disposable public build pointer")):
        job, = [j for j in jobs if j["name"] == name]
        require(job["conclusion"] == "success" and job["run_attempt"] == 1 and job["run_id"] == build
                and any(s["name"] == step and s["conclusion"] == "success" for s in job["steps"]))
        if name == "independent":
            independent_id = job["id"]
    marker, = re.findall(r"\bVL_RELEASE (\d+) ([a-f0-9]{40}) ([a-f0-9]{40}) ([a-f0-9]{64}) ([a-f0-9]{64})\s*$",
                         job_log(independent_id), re.M)
    rid, head, revision, main_hash, mirror_hash = marker
    require((rid, head) == (str(build), source))
    probe = "?review="+str(int(os.environ["GITHUB_RUN_ID"]))
    mirror = "https://pankagsaini.github.io/lab/"
    require(sha256(public_file("https://volatilitylab.in/release.sha256"+probe)).hexdigest() == main_hash)
    require(public_file(mirror+"build.txt"+probe) == (revision+"\n").encode())
    require(sha256(public_file(mirror+"release.sha256"+probe)).hexdigest() == mirror_hash)
    receipt = public_file("https://raw.githubusercontent.com/pankagsaini/lab/delivery/delivery.txt"+probe)
    proof = re.fullmatch(revision+"\n"+mirror_hash+r"\n([1-9]\d*)\n", receipt.decode("ascii"))
    require(proof)
    sync = proof[1]
    # A delivery receipt may outlive a failed or still-running subsequent sync.
    url = "https://api.github.com/repos/pankagsaini/lab/actions/workflows/sync.yml/runs?branch=main&per_page=10"
    history = json.loads(public_file(url))["workflow_runs"]
    require(all(r["status"] == "completed" for r in history))
    latest = max(history, key=lambda r: (timestamp(r["created_at"]), r["id"]))
    delivered, = [r for r in history if r["id"] == int(sync)]
    for r in (delivered, latest):
        require(r["head_repository"]["full_name"] == "pankagsaini/lab" and r["head_branch"] == "main"
                and r["path"] == ".github/workflows/sync.yml" and r["run_attempt"] == 1
                and r["event"] in ("schedule", "workflow_dispatch") and r["conclusion"] == "success"
                and timestamp(r["created_at"]) <= timestamp(r["updated_at"]) <= now
                and started <= timestamp(r["updated_at"]))
    require(watch.api("git/ref/heads/public-site")["object"]["sha"] == revision)
    require(latest_build(now) == (build, source, started))
    return (f"Both served manifests match {link(build)} and the delivery receipt for "
            f"[mirror run {sync}](https://github.com/pankagsaini/lab/actions/runs/{sync}).")


def latest_archive(now):
    since = datetime.fromisoformat(DAY+"T16:47:00+05:30")
    flow = "session-archive.yml"
    runs = [r for r in watch.runs(flow) if since <= timestamp(r["created_at"]) <= now]
    run = max(runs, key=lambda r: timestamp(r["created_at"]))
    trusted(run, flow)
    jobs = watch.api(f"actions/runs/{run['id']}/jobs")["jobs"]
    for name, step in (("update", "Validate the two public coverage receipts"),
                       ("publish", "Commit validated data to its fixed publication branch")):
        job, = [j for j in jobs if j["name"] == name]
        require(job["conclusion"] == "success" and any(
            s["name"] == step and s["conclusion"] == "success" for s in job["steps"]))
    return run["id"]


def latest_snapshot(now):
    since = datetime.fromisoformat(DAY+"T22:37:00+05:30")
    flow = "snapshot-recovery.yml"
    runs = [r for r in watch.runs(flow) if since <= timestamp(r["created_at"]) <= now
            and r["display_title"] in ("Full snapshot", "Full snapshot "+DAY)]
    run = max(runs, key=lambda r: timestamp(r["created_at"]))
    trusted(run, flow)
    jobs = watch.api(f"actions/runs/{run['id']}/jobs")["jobs"]
    recover, = [j for j in jobs if j["name"] == "recover"]
    notify, = [j for j in jobs if j["name"] == "notify"]
    require(recover["conclusion"] == notify["conclusion"] == "success")
    require(any(s["name"] == "Reconcile owner alert for missing data, collector outages or storage"
                and s["conclusion"] == "success" for s in notify["steps"]))
    return run["id"], job_log(recover["id"])


def link(run):
    require(type(run) is int and run > 0)
    return f"[Run {run}](https://github.com/{REPO}/actions/runs/{run})"


def current_blockers(issues):
    blockers = []
    if os.environ.get("FREEZE_CHECKS") != ALL_PASSED:
        blockers.append("A required monitoring job, D1 check or incident update did not succeed.")
    open_items = [str(i["number"]) for i in issues if i["state"] == "open"
                  and any((i.get("body") or "").startswith(m) for m in INCIDENTS)]
    if open_items:
        blockers.append("Review active monitoring incidents #"+", #".join(open_items)+".")
    return blockers


def review(stage, now, folder, issues, *, previous=None):
    notes, blockers = [], []
    try:
        before, after = observation("before"), observation("after")
        notes.append(storage_check(before, after)+" "+link(before["run"])+" · "+link(after["run"]))
    except Exception:
        blockers.append("27 December cleanup, protected data or account usage is unverified. Check the two D1 reports.")
    if stage == "cleanup":
        return ("Cleanup needs review" if blockers else "Cleanup verified"), notes, blockers
    blockers.extend(current_blockers(issues))
    try:
        closing = None
        if stage != "final":
            require(previous)
            closing = closing_record(previous)
        archive = latest_archive(now)
        run, text = latest_snapshot(now)
        notes.append(session_check(folder, now, {g: watch.receipt(g) for g in GROUPS}, text, closing=closing)
                     +" "+link(archive)+" · "+link(run))
    except Exception:
        blockers.append("Check the original 28 December closing review, recovery, coverage receipts and collector limits.")
    if not blockers:
        try:
            notes.append(publication(now))
        except Exception:
            blockers.append(DELIVERY)
    title = HOLD if blockers else READY
    notes.append("Keep monitoring and urgent data, security and provider repairs available throughout the year.")
    return title, notes, blockers


def deliver(now, folder, api=gh):
    stage = window(now)
    if not stage:
        return
    path = BASE+"/issues"
    pages = api("GET", path+"?state=all&creator=github-actions%5Bbot%5D&per_page=100", paginate=True)
    issues = [i for page in pages for i in page if i["user"]["login"] == BOT and "pull_request" not in i]
    threads = [i for i in issues if (i.get("body") or "").startswith(MARK)]
    require(len(threads) <= 1)
    if threads:
        item, = threads
        path += "/"+str(item["number"])+"/comments"
        pages = api("GET", path+"?per_page=100", paginate=True)
        messages = [c for page in pages for c in page if c["user"]["login"] == BOT]
    else:
        messages = []
    key = "<!-- review-"+("cleanup" if stage == "cleanup" else "final")+"-"
    completed = [m for m in messages if m["body"].startswith(key+"done -->")]
    prior_ready = next((m for m in completed if "### "+READY in m["body"]), None)
    if completed and not prior_ready:
        return
    # Only a previously qualified closing check may wait for a delayed sync.
    previous = next((int(match[1]) for m in reversed(messages)
                     if (match := re.search(r"^<!-- closing-run ([1-9]\d*) -->$", m["body"], re.M))), None)
    title, notes, blockers = review(stage, now, folder, issues, previous=previous)
    delayed = blockers == [DELIVERY]
    if stage == "final" and (delayed or not blockers):
        previous = int(os.environ["GITHUB_RUN_ID"])
    if prior_ready:
        if not blockers:
            return
        # Replace the positive status as well as notifying the owner. If the
        # notification fails, a later run must still finish posting the hold.
        cid = prior_ready["id"]
        require(type(cid) is int and cid > 0)
        replacement = REVOKED+"\n\n### "+HOLD+"\n\nLater monitoring superseded the earlier decision."
        if delayed:
            replacement += f"\n{DELIVERY}\n<!-- closing-run {previous} -->"
        edited = api("PATCH", BASE+"/issues/comments/"+str(cid), {"body": replacement})
        require(edited["user"]["login"] == BOT and edited["body"] == replacement)
    revoked = bool((prior_ready and not delayed) or any(
        m["body"].startswith(REVOKED) and DELIVERY not in m["body"] for m in messages))
    if revoked:
        title = HOLD
        blockers.insert(0, "Later monitoring invalidated the earlier decision. Review the latest checks.")
    # Allow late observations or a still-running recovery to finish. A missing
    # result must turn into an explicit hold, never a successful default.
    done = (not blockers or revoked or (delayed and stage == "delivery" and now.strftime("%H%M") >= "1145") or
            (not delayed and stage in ("missed", "delivery")) or
            (stage == "cleanup" and now.hour >= 10) or
            (not delayed and stage == "final" and now.strftime("%H%M") >= "2340"))
    flag = key+("done" if done else "delivery" if delayed else "pending")+" -->"
    if not prior_ready and flag in [m["body"].splitlines()[0] for m in messages if m["body"]]:
        return
    if threads and item["state"] == "closed":
        reopened = api("PATCH", BASE+"/issues/"+str(item["number"]), {"state": "open"})
        require(reopened["state"] == "open" and reopened["body"].startswith(MARK))
    if not threads:
        item = api("POST", path, {"title": "Volatility Lab · 27 and 28 December 2026 freeze review",
                   "body": MARK+"\n\nDated checks only. A missing result means the freeze remains on hold."})
        require(item["user"]["login"] == BOT and item["body"].startswith(MARK))
        path += "/"+str(item["number"])+"/comments"
    status = title if done else "Evidence pending · freeze on hold"
    lines = [flag, "", f"### {status}", "", now.strftime("%d %B %Y %H:%M IST"), ""]
    if previous and (delayed or title == READY):
        lines.append(f"<!-- closing-run {previous} -->")
    lines += ["- "+line for line in blockers+notes]
    lines += ["", link(int(os.environ["GITHUB_RUN_ID"]))]
    if done:
        lines.append("@"+REPO.split("/")[0])
    body = "\n".join(lines)
    result = api("POST", path, {"body": body})
    require(result["body"] == body and result["user"]["login"] == BOT)
    print(status)


if __name__ == "__main__":
    now = datetime.now(IST)
    if window(now):
        try:
            require(os.environ["GITHUB_REPOSITORY"] == REPO and os.environ["GITHUB_REF"] == "refs/heads/master"
                    and os.environ["GITHUB_REF_PROTECTED"] == "true" and os.environ["GITHUB_RUN_ATTEMPT"] == "1")
            deliver(now, Path(os.environ["RUNNER_TEMP"]))
        except Exception:
            raise SystemExit("::error::Freeze review not confirmed. Hold the freeze and verify the GitHub evidence.") from None
