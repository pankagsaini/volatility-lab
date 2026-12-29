"""One aggregate weekly bulletin from existing GitHub evidence. No broker or Drive calls."""
from datetime import datetime, time, timedelta
import os

from scripts import archive_watchdog as watch
from scripts.capture_health_issue import gh
from scripts.check_capture_health import GROUPS, IST
from volatility_lab.core.market_calendar import is_trading_day

REPO = "pankagsaini/volatility-lab"
BOT = "github-actions[bot]"
MARK = "<!-- vl-weekly-health-v1 -->"
INCIDENTS = {
    "<!-- volatility-lab-capture-health -->": "Capture or publication",
    "<!-- volatility-lab-continuity -->": "Automation",
    "<!-- volatility-lab-publication-read -->": "Published files",
    "<!-- volatility-lab-eod-recovery -->": "Recovery",
    "<!-- vl-d1-budget -->": "D1",
}


def friday(now):
    local = now.astimezone(IST)
    end = local.date() - timedelta(days=(local.weekday() - 4) % 7)
    due = datetime.combine(end, time(22, 30), IST)
    # One bounded window with catch-up, including a delayed scheduler.
    return end if due <= local < due + timedelta(hours=12) else None


def totals(receipts, end):
    start = end - timedelta(days=6)
    found = expected = missing = 0
    for i in range(7):
        day = start + timedelta(days=i)
        for group, symbols in GROUPS.items():
            row = receipts[group].get(day.isoformat()) or {}
            if row.get("exchangeClosed") is True and not row.get("coverage"):
                if is_trading_day(day, include_special=True):
                    missing += len(symbols)
                continue
            if not row and not is_trading_day(day, include_special=True):
                continue
            for symbol in symbols:
                cov = row.get("coverage", {}).get(symbol, {})
                a, b = cov.get("nativeMinutes"), cov.get("expectedMinutes")
                if (not row.get("digest") or symbol in row.get("missing", ())
                        or type(a) is not int or type(b) is not int or not 0 <= a <= b or b <= 0):
                    missing += 1
                    continue
                found += a
                expected += b
    return found, expected, missing


def summary(receipts, issues, end):
    """Only numeric totals and allowlisted issue types. Never relay arbitrary text."""
    native, count, absent = totals(receipts, end)
    opened, resolved = [], set()
    start = end - timedelta(days=6)
    for row in issues:
        body = row.get("body") or ""
        if "pull_request" in row or row.get("user", {}).get("login") != BOT:
            continue
        if row.get("state") == "closed" and row.get("closed_at") and type(row.get("number")) is int:
            closed = datetime.fromisoformat(row["closed_at"])
            if (closed.tzinfo and start <= closed.astimezone(IST).date() <= end
                    and any(body.startswith(marker) for marker in INCIDENTS)):
                resolved.add(row["number"])
        if row.get("state") != "open":
            continue
        for marker, category in INCIDENTS.items():
            if body.startswith(marker) and type(row.get("number")) is int and row["number"] > 0:
                opened.append(f"{category} #{row['number']}")
    lines = [f"### Volatility Lab · {start} to {end} IST", ""]
    if count:
        lines.append(f"Google captured {native:,} of {count:,} expected index-minutes in the verified reports. "
                     f"{count-native:,} were absent from those captures.")
    else:
        lines.append("No verified native capture totals were available.")
    if absent:
        lines.append(f"{absent} index-session reports need verification and are excluded from the totals.")
    lines.append("D1 recovery and paired IV require separate evidence.")
    lines.append(f"Weekly review · Monitoring tickets closed this week · {len(resolved)}. "
                 "Closure alone does not confirm missing quotes were recovered.")
    if str(start) <= "2026-12-28" <= str(end):
        lines.append("28 December · #351 closed with documented gaps. At acceptance, 1,954 of 1,955 "
                     "front IV pairs were verified. One separate option book was missing.")
    if str(start) <= "2026-12-29" <= str(end):
        lines.append("29 December · #367 documented 1,894 of 1,955 complete front IV pairs. "
                     "The 61 gaps remain blank (27 missing calls and 34 missing puts).")
    lines += ["", "Open monitoring issues include " + ", ".join(sorted(set(opened))) + "."
              if opened else "No open monitoring issues were found in the tracked categories."]
    return "\n".join(lines)


def recovery_notes(now, end, receipts):
    """Count successful reviews performed this week, including a prior session checked late."""
    from scripts.recovery_evidence import recent

    first = end - timedelta(days=6)
    lines = []
    full = recent(now, watch.api)
    for day, row in sorted(full.items()):
        if str(first) <= day <= str(end):
            lines.append(f"- {day} · {row['full']}/{row['expected']} complete index-minutes, "
                         f"{row['fallback']} Google fallback chains, "
                         f"{row['expected']-row['full']} recorded front IV gaps. "
                         f"[EOD run](https://github.com/{REPO}/actions/runs/{row['run']})")
    runs = watch.api(f"actions/workflows/{watch.RECOVERY}/runs?branch=master&per_page=100")["workflow_runs"]
    eligible = [r for r in runs if first <= datetime.fromisoformat(r["updated_at"]).astimezone(IST).date() <= end
                and r["head_branch"] == "master" and r["head_repository"]["full_name"] == REPO]
    for day in sorted(set().union(*receipts.values())):
        if not str(first-timedelta(days=7)) <= day <= str(end):
            continue
        sources = {}
        for group, symbols in GROUPS.items():
            row = receipts[group].get(day, {})
            if row.get("digest") and not watch.covered_by_primary(day, row):
                for symbol in symbols:
                    if row.get("coverage", {}).get(symbol, {}).get("missingNativeRanges"):
                        sources[symbol] = row["digest"]
        if sources and eligible:
            key = watch.pass_name(day, sources, True)
            archived = watch.receipt_run(key+"-archived", eligible)
            if archived and archived > max(watch.receipt_run(key, eligible) or 0,
                                           watch.receipt_run(key+"-incomplete", eligible) or 0):
                lines.append(f"- {day} · Option candle review finished with gaps. Unreturned bars remain excluded. "
                             f"[Review](https://github.com/{REPO}/actions/runs/{archived})")
    if not full:
        lines.append("No verified five-index EOD receipt was available for this reporting window.")
    return lines


def deliver(now, api=gh, read=watch.receipt, *, notes=None):
    end = friday(now)
    if not end:
        return
    owner = REPO.split("/")[0]
    base = "repos/" + REPO + "/issues"
    since = datetime.combine(end - timedelta(days=6), time(), IST).isoformat()
    key = f"<!-- week-ending-{end} -->"
    pages = api("GET", base + "?state=all&creator=github-actions%5Bbot%5D&per_page=100", paginate=True)
    issues = [i for page in pages for i in page if "pull_request" not in i and i.get("user", {}).get("login") == BOT]
    threads = [i for i in issues if (i.get("body") or "").startswith(MARK)]
    if len(threads) > 1:
        raise ValueError("Multiple weekly threads")
    if threads:
        item = threads[0]
    else:
        # A permanently closed discussion keeps routine summaries out of the incident queue.
        item = api("POST", base, {"title": "Volatility Lab weekly health reports",
                                  "body": MARK + "\n\nWeekly summaries appear below. Urgent findings use separate issues."})
    if item["user"]["login"] != BOT or not item["body"].startswith(MARK) or type(item["number"]) is not int:
        raise ValueError("Unexpected summary destination")
    url = base + "/" + str(item["number"])
    if item["state"] == "open":
        if api("PATCH", url, {"state": "closed"})["state"] != "closed":
            raise ValueError("Summary thread is still open")
    url += "/comments"
    pages = api("GET", url + "?per_page=100&since=" + since.replace("+", "%2B"), paginate=True)
    prior = [c["body"] for page in pages for c in page if c.get("user", {}).get("login") == BOT
             and (c.get("body") or "").startswith(key)]
    if prior:
        prefix = key + f"\n\n@{owner}\n\n### Volatility Lab · {end - timedelta(days=6)} to {end} IST\n"
        if len(prior) != 1 or not prior[0].startswith(prefix) or "D1 recovery and paired IV" not in prior[0]:
            raise ValueError("Existing weekly notification incomplete or duplicated")
        return
    receipts = {g: read(g) for g in GROUPS}
    body = key + f"\n\n@{owner}\n\n" + summary(receipts, issues, end)
    if notes:
        try:
            extra = notes(now, end, receipts)
        except Exception:
            extra = ["Recovery summary could not be verified. Check the dated reports."]
        body += "\n\n### Verified recovery\n\n" + "\n".join(extra)
    receipt = api("POST", url, {"body": body})
    if receipt.get("body") != body or receipt.get("user", {}).get("login") != BOT:
        raise ValueError("Weekly bulletin was not confirmed")


if __name__ == "__main__":
    if (os.environ.get("GITHUB_REPOSITORY") != REPO or os.environ.get("GITHUB_REF") != "refs/heads/master"
            or os.environ.get("GITHUB_ACTIONS") != "true"):
        raise SystemExit("Unexpected weekly report target")
    deliver(datetime.now(IST), notes=recovery_notes)
