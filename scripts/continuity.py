"""Repair missed production runs and check private backup and published session receipts."""
import argparse
from datetime import date, datetime, time, timedelta
import json
import os
from functools import cache
from pathlib import Path
import socket
import ssl
import subprocess

from scripts import archive_watchdog as watch, publication_monitor as publication
from scripts.credential_status import status as recovery_status
from scripts.check_capture_health import GROUPS, IST, MINUTE, PUBLIC, fetch, sessions, targets

PAGES = "pages.yml"
IV = "expiry-iv.yml"
SNAPSHOTS = "snapshot-recovery.yml"
ACTIVE = (PAGES, IV, watch.ARCHIVE, watch.RECOVERY, SNAPSHOTS)
HOUR = 60 * MINUTE
MAX_AGE = {PAGES: HOUR, IV: 30 * MINUTE, watch.ARCHIVE: 3 * HOUR, watch.RECOVERY: HOUR, SNAPSHOTS: 2 * HOUR}
SCHEDULER = "volatility-lab-scheduler[bot]"
DOMAIN = "volatilitylab.in"
# Verified lower bound from NIXI. Avoid polling the registry on every run for most of the year.
REGISTERED_UNTIL = date(2027, 11, 7)


def command(name, *args):
    if name not in ACTIVE:
        raise ValueError("Workflow outside production allowlist")
    subprocess.run(["gh", "workflow", *args[:1], name, *args[1:]], check=True, timeout=35)


def enabled(name, *, repair=True):
    if name not in ACTIVE:
        raise ValueError("Unexpected workflow")
    path = f"actions/workflows/{name}"
    state = watch.api(path)["state"]
    if repair and state == "disabled_inactivity":
        command(name, "enable")
        state = watch.api(path)["state"]
    return state == "active"


def run_alerts(name, history, now):
    """Keep the failure visible while the retry is queued or running."""
    issues = []
    active = [r for r in history if r["status"] != "completed"]
    if any(now - datetime.fromisoformat(r["created_at"]) >= MAX_AGE[name] for r in active):
        issues.append(f"{name} has an overdue queued or running job. Check the runner and concurrency queue.")
    completed = [r for r in history if r["status"] == "completed" and r["conclusion"] != "skipped"]
    if completed and completed[0]["conclusion"] in ("timed_out", "startup_failure", "action_required"):
        issues.append(f"{name} stopped with {completed[0]['conclusion']}. Check runner limits and permissions.")
    elif len(completed) >= 2 and all(r["conclusion"] != "success" for r in completed[:2]):
        issues.append(f"Consecutive {name} failures. Review the job logs.")
    return issues


def scheduler_alerts(now, history):
    last = next((r for r in history if r["display_title"] == "Cloudflare backup"
                 and (r.get("actor") or {}).get("login") == SCHEDULER and r.get("run_attempt") == 1
                 and r["status"] == "completed" and r["conclusion"] == "success"), None)
    if not last or not now - 4 * HOUR < datetime.fromisoformat(last["created_at"]) <= now:
        return ["No successful Cloudflare health check in four hours. Check the Worker, its authorization and the workflow logs."]
    return []


def tls_expiry(host):
    context = ssl.create_default_context()
    with socket.create_connection((host, 443), timeout=8) as conn:
        with context.wrap_socket(conn, server_hostname=host) as secure:
            return datetime.fromtimestamp(ssl.cert_time_to_seconds(secure.getpeercert()["notAfter"]), IST)


def registration_expiry():
    record = fetch("https://rdap.nixiregistry.in/rdap/domain/" + DOMAIN)
    if record["ldhName"].lower() != DOMAIN:
        raise ValueError("Unexpected registry record")
    return min(datetime.fromisoformat(e["eventDate"]).astimezone(IST).date()
               for e in record["events"] if e["eventAction"] == "expiration")


def domain_alerts(now):
    alerts = []
    for host in (DOMAIN, "www." + DOMAIN):
        try:
            expiry = tls_expiry(host)
            if expiry <= now + timedelta(days=14):
                alerts.append(f"{host} HTTPS certificate expires {expiry:%Y-%m-%d}. Check DNS and Pages renewal.")
        except (OSError, KeyError, ValueError):
            alerts.append(f"{host} DNS or trusted HTTPS connection failed. Check GitHub Pages.")
    threshold = now.date() + timedelta(days=60)
    if threshold >= REGISTERED_UNTIL:
        try:
            expiry = registration_expiry()
            if expiry <= threshold:
                alerts.append(f"{DOMAIN} registration expires {expiry}. Verify GoDaddy renewal and payment.")
        except (OSError, KeyError, TypeError, ValueError):
            alerts.append("Domain renewal unverified at the registry. Confirm the new expiry in GoDaddy.")
    return alerts


def backlog_pending(history):
    """Use the latest full sweep. A targeted pass cannot clear older work."""
    states = {}
    for status in ("pending", "clear"):
        receipts = watch.api(f"actions/artifacts?name=upstox-backlog-{status}&per_page=30")
        for receipt in receipts["artifacts"]:
            if not receipt["expired"]:
                states[receipt["workflow_run"]["id"]] = status
    return next((states[r["id"]] == "pending" for r in history
                 if r["status"] == "completed" and r["id"] in states), False)


def recent_calendar_outage(now, checked, data, name):
    """A single network failure can use the reviewed circulars for at most six hours."""
    from volatility_lab.core.derivatives_holidays import ISSUED, NOTICES, calendar_2027
    other = "BSE" if name == "NSE" else "NSE"
    try:
        last = datetime.fromisoformat(data["source_success_at"][name])
        return (data.get("source_unavailable") == [name] and set(data["source_years"]) == {other}
                and datetime.fromisoformat(data["source_success_at"][other]) == checked
                and now - 6*HOUR <= last < checked <= now
                and ISSUED <= now.date() <= date(2027, 12, 23)
                and not data.get("review_days") and not data.get("review_years")
                and data["years"]["2027"] == calendar_2027()
                and data["circulars"]["2027"] == {"issued": ISSUED.isoformat(), "notices": NOTICES})
    except (KeyError, ValueError, TypeError):
        return False


def calendar_alerts(now, data):
    """Escalate failed rollover checks without treating every autumn as an outage."""
    today = now.date()
    checked = datetime.fromisoformat(data["checked_at"])
    through = data["verified_through"]
    if (data["schema"] != 1 or type(through) is not int or not checked.tzinfo
            or sorted(data["years"]) != [str(year) for year in range(2027, through + 1)] or through < 2026):
        raise ValueError("Invalid published calendar")
    alerts = []
    if not now - 36 * HOUR <= checked <= now + 5 * MINUTE:
        alerts.append("Published exchange calendar check is stale. Inspect the Pages calendar step.")
    # A recent build can reuse an old calendar when either parser or feed fails.
    for name in ("NSE", "BSE"):
        if "source_years" in data and name not in data["source_years"]:
            warning = (f"{name} calendar refresh failed. Last success: "
                       f"{data.get('source_success_at', {}).get(name, 'unknown')}.")
            if recent_calendar_outage(now, checked, data, name):
                print("::warning::"+warning+" Retaining verified circulars.")
            else:
                alerts.append(warning)
    if data.get("review_days"):
        alerts.append("Review dated NFO/BFO session hours for " + ", ".join(data["review_days"]))
    deadline = date(today.year, 12, 24)
    if through < today.year or (today >= deadline and through == today.year):
        alerts.append(f"Awaiting matching NSE and BSE calendars for {through + 1}. "
                      "Check the exchange feeds and dated NFO/BFO fallback.")
    if data.get("review_years"):
        alerts.append("Exchange schedules conflict or a verified holiday was removed. Review the calendar build.")
    if now.hour >= 10:
        key = today.isoformat()
        record = data["years"].get(str(today.year), {})
        if record.get("muhurat") == key and not data.get("dated_nfo", {}).get(key):
            alerts.append("Muhurat hours are unverified. Check today's NFO and BFO session windows.")
    return alerts


def api_budget():
    # Check the actual job identity, not an anonymous runner IP or a local PAT.
    if os.environ.get("GITHUB_ACTIONS") != "true":
        return []
    raw = subprocess.check_output(["gh", "api", "rate_limit"], timeout=25)
    core = json.loads(raw)["resources"]["core"]
    if core["remaining"] * 5 <= core["limit"]:
        return ["GitHub REST has 20% or less of the current hourly allowance left. Check Actions request volume."]
    return []


def due(history, now, since, cooldown, *, verified=None):
    if any(r["status"] != "completed" for r in history):
        return False
    if any(datetime.fromisoformat(r["updated_at"]) >= now - cooldown for r in history):
        return False
    return not any(datetime.fromisoformat(r["created_at"]) >= since and r["conclusion"] == "success"
                   and (verified is None or verified(r)) for r in history)


def full_snapshot(run, day):
    """Require a full report for this session, including successful issue reconciliation."""
    if (run.get("event") not in ("schedule", "workflow_dispatch")
            or run.get("display_title") not in ("Full snapshot", f"Full snapshot {day}")):
        return False
    # A delayed scheduled run may have found no closed session. Only a report
    # covering all five indices sets RECOVERY_DAY and enables this step.
    jobs = watch.api(f"actions/runs/{run['id']}/jobs")["jobs"]
    return any(step["name"] == "Reconcile owner alert for missing data, collector outages or storage"
               and step["conclusion"] == "success" for job in jobs for step in job["steps"])


def snapshot_budget(history, since):
    """Bound automatic dispatches between session cutoffs, even on persistent failures."""
    return sum(run.get("event") == "workflow_dispatch" and datetime.fromisoformat(run["created_at"]) >= since
               for run in history) < 2


def snapshot_cutoff(now, windows):
    """Let the EOD cron run first. Match the audit's IST rollover at 08:00."""
    day = now.date() - timedelta(days=int(now.hour < 8))
    ends = [end for periods in windows.values() for _, end in periods]
    if not ends or day < date(2026, 12, 15):
        return None
    # The 21 December D1 outage needs a fresh full pass after the UTC reset.
    # Allow 55 minutes for 142 missing two-minute blocks per index to seal.
    if day == date(2026, 12, 21):
        ready = datetime(2026, 12, 22, 6, 25, tzinfo=IST)
        return ready if now >= ready else None
    ready = max(max(ends) + 2 * MINUTE, datetime.combine(day, time(16, 17), IST))
    return ready if now >= ready + 5 * MINUTE else None


def snapshot_window(now, day, first, history):
    """Require a second full pass after 22:37, keeping the original daily budget."""
    late = datetime.combine(day, time(22, 37), IST)
    if day == date(2026, 12, 21) or first >= late or now < late + 10 * MINUTE:
        return first, history, []
    # Skipped runs made no D1 reads. Queued work and actual failures retain
    # the normal overlap guard and cooldown. Manual runs still count below.
    active = [r for r in history if r["conclusion"] != "skipped"]
    latest = next((r for r in active if datetime.fromisoformat(r["created_at"]) >= late
                   and r["display_title"] in ("Full snapshot", f"Full snapshot {day}")), None)
    if latest and latest["status"] == "completed" and latest["conclusion"] != "success":
        return late, active, [f"{day} late full snapshot failed. Review the 22:37 IST recovery."]
    return late, active, []


def needs_publication(report):
    pending = report.with_suffix(".pending.json")
    return (report.exists() and any(f.startswith(PUBLIC) for f in json.loads(report.read_bytes()))
            or pending.exists() and bool(json.loads(pending.read_bytes())))


def page_cutoff(now):
    # Normal runs have first chance. Never replay three old builds in a row.
    return max(t for offset in (0, 1) for h in (8, 17, 20)
               if (t := datetime.combine(now.date() - timedelta(days=offset), time(h, 30), IST)) <= now - 15 * MINUTE)


def replay_quality(expected, published, openings=None):
    """Check the native minute and paired quote evidence from both collectors."""
    alerts, lines = [], []
    for row in published:
        sym = row["symbol"]
        close = expected.get("BFO" if sym == "SENSEX" else "NFO")
        if not close or row["date"] != close.date().isoformat():
            continue
        by_expiry = row.get("coverageByExpiry", {})
        data = by_expiry.get(row.get("expiry")) or row.get("coverage")
        if not data:
            alerts.append(f"{sym} {row['date']} has no capture coverage receipt.")
            continue
        native, total = data["nativeMinutes"], data["expectedMinutes"]
        recovered = data.get("candleOnlyMinutes", 0)
        unresolved = total - native - recovered
        points = data.get("nativePoints")
        trades, books = data.get("atmTradePairs"), data.get("atmBookPairs")
        expiry = data.get("pairedExpiry") or row.get("expiry")
        # From the first session after the receipt change, a later replay
        # contract must never stand in for an unidentified front contract.
        if row["date"] >= "2026-12-29":
            if not expiry or ("pairedExpiry" in data and data["pairedExpiry"] != expiry):
                alerts.append(f"{sym} {row['date']} missing measured quote expiry.")
            if points is None:
                alerts.append(f"{sym} {row['date']} missing paired quote counts.")
            elif (type(points) is not int or points > total
                  or type(data.get("atmTradePairsAt0922")) is not int
                  or type(trades) is not int or not 0 <= data["atmTradePairsAt0922"] <= min(1, trades)):
                alerts.append(f"{sym} {row['date']} inconsistent paired quote evidence.")
        if expiry is not None:
            try:
                if date.fromisoformat(expiry).isoformat() != expiry or expiry < row["date"]:
                    raise ValueError
            except (TypeError, ValueError):
                alerts.append(f"{sym} {row['date']} invalid coverage expiry.")
                continue
        label = f"{sym} {row['date']} {expiry or '· expiry unrecorded'}"
        line = (f"{label} · {native}/{total} native minutes, {recovered} candle-only, "
                f"{unresolved} unresolved in native/candle archive")
        # Count scheduled minutes, not just the observations that survived.
        missing = data.get("missingNativeRanges", []) + data.get("missingBookRanges", [])
        # Both collectors reserve the earlier of 15:15 and close minus
        # 15 minutes, clamped to the actual open (including evening trading).
        opened = (openings or {}).get("BFO" if sym == "SENSEX" else "NFO")
        protected_at = min(close.replace(hour=15, minute=15), close - 15 * MINUTE)
        exit_mark = max(opened or protected_at, protected_at).strftime("%H:%M")
        protected = any(interval[:5] <= exit_mark <= interval[-5:] for interval in missing)
        if total <= 0 or not 0 <= native <= total or recovered < 0 or native * 100 < 95 * total:
            alerts.append(f"{label} below 95% scheduled native coverage. {line}")
        if data.get("nativeClose") is False or data.get("bookAtClose") is False or protected:
            alerts.append(f"{label} missing protected exit or closing evidence. {line}")
        if unresolved < 0 or unresolved != data.get("unresolvedMinutes", unresolved):
            alerts.append(f"{label} inconsistent replay minute totals.")
        if points is None:
            line += " · legacy receipt, paired evidence unknown"
        else:
            line += (f" · fresh ATM trade pairs {trades}/{points}, sized book pairs {books}/{points}, "
                     f"09:22 trade pairs {data.get('atmTradePairsAt0922', 0)}")
            # Book updates can be current even when one ATM leg has not traded.
            # Keep both measures visible. Quotes alone never prove a trade.
            if (not all(type(n) is int for n in (points, trades, books)) or points <= 0
                    or not 0 <= trades <= points or not 0 <= books <= points):
                alerts.append(f"{label} invalid paired coverage counts. {line}")
            else:
                if books * 2 < max(points, total):
                    alerts.append(f"{label} fewer than half have fresh sized ATM books. {line}")
                if trades * 2 < max(points, total):
                    if (trades * 10 >= max(points, total) and books * 100 >= 95 * max(points, total)
                            and native * 100 >= 95 * total and not protected
                            and data.get("nativeClose") is True and data.get("bookAtClose") is True):
                        line += " · low trade coverage despite fresh books. Research only, no implied fills."
                    else:
                        alerts.append(f"{label} fewer than half have fresh ATM trades. "
                                      f"A sized book does not establish a recent trade. {line}")
        if unresolved > 0:
            print(f"::warning::{line}")
        lines.append(line)
    if lines:
        print("\n".join(lines))
        if os.environ.get("GITHUB_STEP_SUMMARY"):
            with open(os.environ["GITHUB_STEP_SUMMARY"], "a", encoding="utf-8") as report:
                report.write("\n### Session coverage by index\n\n")
                report.writelines(f"- {line}\n" for line in lines)
    return alerts



def coverage_audit(expected, receipts):
    """Use verified collector receipts even when the desk publishes no replays."""
    missing, rows, gaps = set(), [], {}
    for group, symbols in GROUPS.items():
        for symbol in symbols:
            close = expected.get("BFO" if symbol == "SENSEX" else "NFO")
            if not close:
                continue
            day = close.date().isoformat()
            entry = receipts[group].get(day, {})
            coverage = entry.get("coverage", {}).get(symbol)
            if (not entry.get("digest") or not coverage or symbol in entry.get("missing", [])
                    or symbol in entry.get("pendingDailyClose", [])):
                missing.add((day, symbol))
                continue
            rows.append({"symbol": symbol, "date": day, "coverage": coverage})
            if coverage["missingNativeRanges"] and not watch.covered_by_primary(day, entry):
                gaps.setdefault(day, {})[symbol] = entry["digest"]
    return missing, rows, gaps


def history_sources(receipts, day):
    sources = {}
    for group, symbols in GROUPS.items():
        item = receipts[group].get(day, {})
        if item.get("digest") and not watch.covered_by_primary(day, item):
            for symbol in symbols:
                if item.get("coverage", {}).get(symbol, {}).get("missingNativeRanges"):
                    sources[symbol] = item["digest"]
    return sources


def candle_handoff(receipts, history):
    """Pass only expected receipt names and trusted run IDs to this job's issue step."""
    candidates = {}
    for day in set().union(*receipts.values()):
        sources = history_sources(receipts, day)
        if sources and day >= str(watch.PROOF_FROM) and not any(
                watch.needs_proof(date.fromisoformat(day), rows.get(day, {})) for rows in receipts.values()):
            candidates[day] = watch.pass_name(day, sources, True)
    runs = [run["id"] for run in history if run["status"] == "completed" and run["conclusion"] == "success"]
    return {"candidates": candidates, "runs": runs}


def include_previous(gaps, receipts, expected, today):
    """Mirror the watchdog's last imported session even across a holiday and weekend."""
    if not any(close.date() == today for close in expected.values()):
        return
    lower = str(max(watch.PROOF_FROM, today - timedelta(days=watch.SCAN_DAYS)))
    prior = max((day for rows in receipts.values() for day, row in rows.items()
                 if lower <= day < str(today) and row.get("digest")), default=None)
    if prior and (sources := history_sources(receipts, prior)):
        gaps[prior] = sources


def historical_status(day, sources, now, receipts, history):
    """Distinguish saved progress from a missed run. Neither certifies recovery."""
    target = date.fromisoformat(day)
    if now < watch.history_start(target) + 2 * HOUR:
        return []
    refresh = any(watch.needs_proof(target, rows.get(day, {})) for rows in receipts.values())
    key = watch.pass_name(day, sources, True)
    if not refresh and watch.has_receipt(key, history):
        return []
    run = None if refresh else watch.receipt_run(key + "-incomplete", history)
    archived = None if refresh else watch.receipt_run(key + "-archived", history)
    if archived and archived > (run or 0):
        message = f"{day} option history reviewed in run {archived}. Unverified bars remain excluded."
        print(message)
        if path := os.getenv("GITHUB_STEP_SUMMARY"):
            with open(path, "a", encoding="utf8") as summary:
                print("\n"+message, file=summary)
        return []
    if run:
        symbols = ", ".join(sorted(set(sources).intersection(s for group in GROUPS.values() for s in group)))
        return [f"{day} historical recovery incomplete ({symbols or 'see receipt'}). "
                "Missing bars prove neither zero trades nor missing IV. "
                f"[See broker bars and unresolved minutes](https://github.com/pankagsaini/volatility-lab/actions/runs/{int(run)})."]
    reason = "Needs a fresh contract and session inventory." if refresh else "No matching completion receipt."
    if watch.history_deferred(target, now):
        message = f"{day} historical candle recovery pending. {reason} Paused for live IV until at least 16:30 IST."
        if watch.holiday_candidate(target, now):
            message = (f"{day} historical candle recovery pending. {reason} Daytime recovery requires verified "
                       "closure of both derivatives markets. The regular window opens at 16:30 IST.")
        if (not refresh and target == now.date() - timedelta(days=1)
                and watch.has_receipt(key + "-progress", history)):
            print(message)
            if path := os.getenv("GITHUB_STEP_SUMMARY"):
                with open(path, "a", encoding="utf8") as summary:
                    print("\n"+message, file=summary)
            return []
        return [message]
    if not refresh and target == now.date() - timedelta(days=1):
        # A morning checkpoint cannot vouch for a resumed evening pass.
        # Leave the finding open until there is an actual terminal receipt.
        resume = datetime.combine(now.date(), time(16, 30), IST)
        recent = [run for run in history if run.get("updated_at")
                  and max(now - 2 * HOUR, resume) < datetime.fromisoformat(run["updated_at"]) <= now]
        if recent and watch.has_receipt(key + "-progress", recent):
            return [f"{day} historical candles pending. A checkpoint was saved within two hours. "
                    "The pass was capped or is waiting for a second response. "
                    "Only new broker bars count as recovered. "
                    "Automatic retries remain enabled. No completion receipt. Native gaps remain separate."]
    return [f"{day} historical candle check is overdue. {reason} Native gaps remain separately recorded."]


def credential_alerts(now, env):
    warnings = []
    credential = recovery_status(now, env)
    if credential == "due":
        warnings.append("The Upstox recovery credential is expired or due for renewal within 35 days.")
    elif credential == "unknown" and not env.get("UPSTOX_EXPIRES_ON"):
        warnings.append("Upstox expiry unavailable. Set the UPSTOX_EXPIRES_ON repository variable.")
    elif credential not in ("later", "unknown", "missing"):
        warnings.append("The isolated recovery credential check did not report a status.")
    for key, label in (("DRIVE_EXPIRES_ON", "Drive offline access"), ("UPSTOX_EXPIRES_ON", "Upstox")):
        if env.get(key):
            try:
                if date.fromisoformat(env[key]) <= now.date() + timedelta(days=35):
                    warnings.append(f"{label} needs renewal within 35 days.")
            except ValueError:
                warnings.append(f"Invalid {key} date.")
    return warnings


class HistoryPending(ValueError):
    """Successful API call without any candles for the requested session."""


def probe_candles(day, today):
    """Check the same public index route used when the optional recovery secret is absent."""
    root = "https://api.upstox.com/v3/historical-candle/"
    key = "NSE_INDEX%7CNifty%2050/minutes/1"
    url = root + ("intraday/" + key if day == today else f"{key}/{day}/{day}")
    data = fetch(url)
    if day < today and data.get("status") == "success" and data.get("data", {}).get("candles") == []:
        raise HistoryPending("Historical index candles are unavailable")
    if data.get("status") != "success" or not any(
            isinstance(row, list) and len(row) == 7 and str(row[0]).startswith(str(day) + "T")
            for row in data.get("data", {}).get("candles", [])):
        raise ValueError("No dated index candles")
    print("Upstox returned dated NIFTY minute candles.")


def candle_alerts(day, now):
    if day < now.date() and now < watch.history_start(day):
        print(f"{day} Upstox historical candles deferred until 07:15 IST.")
        return []
    try:
        probe_candles(day, now.date())
    except HistoryPending:
        # Escalate a delayed dataset through the issue without failing the
        # scheduler heartbeat. Invalid responses and access errors still fail.
        return [f"{day} Upstox NIFTY history returned no candles. Recovery remains unverified."]
    return []


def main(*, report_only=False):
    now = datetime.now(IST)
    errors = []
    alerts = credential_alerts(now, os.environ)
    # Preserve the publication fallback. Other follow-ups only inspect evidence.
    after_pages = os.environ.get("AFTER_PUBLICATION") == "true"
    repair = os.environ.get("GITHUB_EVENT_NAME") != "workflow_run" or after_pages
    if os.environ.get("ARCHIVE_CATCHUP") == "failure":
        errors.append("Archive catch-up failed. Check the session inventory and Actions dispatch permissions.")
    running = {}
    for name in ACTIVE:
        try:
            if enabled(name, repair=repair):
                running[name] = watch.runs(name)
                alerts.extend(run_alerts(name, running[name], now))
            else:
                alerts.append(f"{name} is paused. Operator pauses are preserved.")
        except Exception as exc:
            errors.append(f"Unable to verify {name} ({type(exc).__name__}).")

    def start(name, since, cooldown, *args, verified=None):
        if (repair and not (after_pages and name == PAGES)
                and name in running and due(running[name], now, since, cooldown, verified=verified)):
            try:
                command(name, "run", "--ref", "master", *args)
                print("Dispatched", name)
                del running[name]
            except Exception as exc:
                errors.append(f"Could not dispatch {name} ({type(exc).__name__}).")

    def guard(label, action):
        try:
            action()
        except Exception as exc:
            if label != "Exchange calendar" or not publication.defer(exc):
                errors.append(f"{label} could not be verified ({publication.diagnostic(exc)}).")

    def storage():
        used = watch.api("actions/cache/usage")["active_caches_size_in_bytes"]
        print("Actions cache MiB", round(used / 2**20))
        if used >= 8_000_000_000:
            alerts.append("Actions cache has reached 8 GB. Verify durable checkpoints before eviction.")
        backups = watch.api("actions/artifacts?name=verified-publication-backup&per_page=10")["artifacts"]
        if not any(not a["expired"] and a["workflow_run"]["head_branch"] == "master" and
                   datetime.fromisoformat(a["created_at"]) > now - 36 * HOUR for a in backups):
            alerts.append("No verified Drive backup within 36 hours. Check the Pages backup step and Drive access.")

        builds = watch.runs(PAGES)
        last = next((r for r in builds if r["conclusion"] in ("success", "failure")), None)
        if last:
            artifacts = watch.api(f"actions/runs/{last['id']}/artifacts")["artifacts"]
            if any(a["name"] == "site-size-alert" for a in artifacts):
                alerts.append("Uncompressed Pages site exceeds the 750 MB review threshold.")
        if not any(r["conclusion"] == "success" and datetime.fromisoformat(r["updated_at"]) > now - 24 * HOUR
                   for r in builds):
            alerts.append("No successful website publication in 24 hours.")

    def market():
        windows = sessions(now.date())
        if any(start <= now <= end + HOUR for group in windows.values() for start, end in group):
            start(IV, now - 14 * MINUTE, 10 * MINUTE)

    def eod_recovery():
        day = now.date() - timedelta(days=int(now.hour < 8))
        first = snapshot_cutoff(now, sessions(day))
        if first and SNAPSHOTS in running:
            history = running[SNAPSHOTS]
            since, eligible, warnings = snapshot_window(now, day, first, history)
            alerts.extend(warnings)
            if not snapshot_budget(history, first):
                if due(eligible, now, since, HOUR, verified=lambda r: full_snapshot(r, day)):
                    alerts.append(f"{day} full snapshot remains unverified after the dispatch limit. Review the EOD runs.")
                return
            running[SNAPSHOTS] = eligible
            if day == date(2026, 12, 21):
                start(SNAPSHOTS, since, 35 * MINUTE, "-f", "day=2026-12-21", "-f", "reset_check=true",
                      verified=lambda r: full_snapshot(r, day))
            else:
                start(SNAPSHOTS, since, HOUR, "-f", f"day={day}", verified=lambda r: full_snapshot(r, day))

    def archive_backlog():
        history = running.get(watch.RECOVERY)
        if history and backlog_pending(history):
            alerts.append("Older Upstox sessions remain pending after a full pass. Check recovery progress.")
            # Preserve capacity for live captures. Reuse the writer's lock,
            # request cap, rolling throttle and settled Drive receipts.
            if now.hour < 7 or now.hour >= 21:
                start(watch.RECOVERY, now, 2 * HOUR)

    def verify():
        calendar = cache(sessions)
        _, expected = targets(now, calendar=calendar)
        openings = {ex: min(start for start, _ in calendar(close.date())[ex])
                    for ex, close in expected.items()}
        if recovery_status(now, os.environ) == "missing":
            guard("Upstox candle access without an optional recovery token",
                  lambda: alerts.extend(candle_alerts(expected["NFO"].date(), now)))
        receipts = {group: watch.receipt(group) for group in GROUPS}
        backlog = {g: watch.import_backlog(rows, now.date()) for g, rows in receipts.items()}
        for group, days in backlog.items():
            if days:
                listed = ", ".join(str(day) for day in days[:8])
                alerts.append(f"{group} has {len(days)} outstanding older archive imports. "
                              f"Oldest dates {listed}. Check {group}-imports.json and the scheduled retry.")
        missing, rows, gaps = coverage_audit(expected, receipts)
        alerts.extend(replay_quality(expected, rows, openings))
        if missing:
            alerts.append("Archive incomplete for " + ", ".join(d + " " + s for d, s in sorted(missing)))
            start(watch.ARCHIVE, now, 2 * HOUR, "-f", "day=" + min(missing)[0])
        elif any(backlog.values()) and (now.hour < 7 or now.hour >= 21):
            start(watch.ARCHIVE, now - 6 * HOUR, 6 * HOUR)
        if watch.RECOVERY in running:
            include_previous(gaps, receipts, expected, now.date())
            history = running[watch.RECOVERY]
            for day, sources in gaps.items():
                alerts.extend(historical_status(day, sources, now, receipts, history))
            Path(os.environ["RUNNER_TEMP"], "continuity.candles.json").write_text(
                json.dumps(candle_handoff(receipts, history)))
        print("Session coverage:", len(rows), "verified,", len(missing), "missing.")
        report = Path(os.environ["RUNNER_TEMP"]) / "capture-health.json"
        if needs_publication(report):
            start(PAGES, now, HOUR)

    def backups():
        if os.environ.get("CLOUDFLARE_DISPATCH") != "true":
            history = watch.api("actions/workflows/capture-health.yml/runs?branch=master&event=workflow_dispatch&per_page=30")
            alerts.extend(scheduler_alerts(now, history["workflow_runs"]))

    start(PAGES, page_cutoff(now), 40 * MINUTE)
    guard("Expiry schedule", market)
    guard("Post-close archive and publication", verify)
    guard("EOD option snapshots", eod_recovery)
    guard("Older candle recovery", archive_backlog)
    guard("Exchange calendar", lambda: alerts.extend(calendar_alerts(now, fetch("https://raw.githubusercontent.com/pankagsaini/volatility-lab/public-site/exchange-calendar.json"))))
    guard("Cache and backup storage", storage)
    guard("Independent scheduler", backups)
    guard("Website certificates and domain", lambda: alerts.extend(domain_alerts(now)))
    guard("GitHub API allowance", lambda: alerts.extend(api_budget()))
    alerts.extend(errors)
    Path(os.environ["RUNNER_TEMP"], "continuity.json").write_text(json.dumps(sorted(set(alerts))))
    print("\n".join(alerts) if alerts else "No other schedule, session or storage findings.")
    return int(bool(errors) or (bool(alerts) and not report_only))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--report-only", action="store_true", help="Leave findings to the owner issue step.")
    raise SystemExit(main(report_only=parser.parse_args().report_only))
