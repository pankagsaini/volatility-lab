"""Repair missed production runs and check private backup and published session receipts."""
import argparse
import base64
from datetime import date, datetime, time, timedelta
import json
import os
from functools import cache
from pathlib import Path
import socket
import ssl
import subprocess

from scripts import archive_watchdog as watch
from scripts.check_capture_health import GROUPS, IST, MINUTE, PUBLIC, fetch, sessions, targets

PAGES = "pages.yml"
IV = "expiry-iv.yml"
DRIVE = "rolling-drive.yml"
SNAPSHOTS = "snapshot-recovery.yml"
ACTIVE = (PAGES, IV, DRIVE, watch.ARCHIVE, watch.RECOVERY, SNAPSHOTS)
HOUR = 60 * MINUTE
MAX_AGE = {PAGES: HOUR, IV: 30 * MINUTE, DRIVE: 5 * HOUR, watch.ARCHIVE: 3 * HOUR, watch.RECOVERY: HOUR, SNAPSHOTS: 2 * HOUR}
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
    if name == DRIVE and not any(r["conclusion"] == "success" and
                                  datetime.fromisoformat(r["updated_at"]) > now - 6 * HOUR for r in history):
        issues.append("No successful private Drive sync in six hours. Check the scheduler and Google offline access.")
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
            alerts.append(f"{name} calendar refresh failed. Last success: "
                          f"{data.get('source_success_at', {}).get(name, 'unknown')}.")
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


def release_alerts(releases):
    alerts = []
    for release in releases:
        tag = release["tag_name"]
        if not tag.startswith("replay-"):
            continue
        assets = release["assets"]
        if len(assets) >= 800:
            alerts.append(f"{tag} has reached 800 of 1,000 GitHub release assets. Review replay storage.")
        if any(a["size"] >= 16 * 2**20 for a in assets):
            alerts.append(f"{tag} has a replay at or above 16 MiB. The Lab transfer limit is 20 MiB.")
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


def due(history, now, since, cooldown):
    if any(r["status"] != "completed" for r in history):
        return False
    for r in history:
        if datetime.fromisoformat(r["created_at"]) >= since and r["conclusion"] == "success":
            return False
        if datetime.fromisoformat(r["updated_at"]) >= now - cooldown:
            return False
    return True


def snapshot_cutoff(now, windows):
    """Let the EOD cron run first. Match the audit's IST rollover at 08:00."""
    day = now.date() - timedelta(days=int(now.hour < 8))
    ends = [end for periods in windows.values() for _, end in periods]
    if not ends or day < date(2026, 12, 15):
        return None
    ready = max(max(ends) + 2 * MINUTE, datetime.combine(day, time(16, 17), IST))
    return ready if now >= ready + 45 * MINUTE else None


def page_cutoff(now):
    # Normal runs have first chance. Never replay three old builds in a row.
    return max(t for offset in (0, 1) for h in (8, 17, 20)
               if (t := datetime.combine(now.date() - timedelta(days=offset), time(h, 30), IST)) <= now - 15 * MINUTE)


def replay_quality(expected, published, openings=None):
    """Expose the public default contract's evidence even after a private recovery pass."""
    alerts, lines = [], []
    for row in published:
        sym = row["symbol"]
        close = expected.get("BFO" if sym == "SENSEX" else "NFO")
        if not close or row["date"] != close.date().isoformat():
            continue
        by_expiry = row.get("coverageByExpiry", {})
        data = by_expiry.get(row.get("expiry")) or row.get("coverage")
        if not data:
            alerts.append(f"{sym} {row['date']} has no public replay coverage receipt.")
            continue
        native, total = data["nativeMinutes"], data["expectedMinutes"]
        recovered = data.get("candleOnlyMinutes", 0)
        unresolved = total - native - recovered
        points = data.get("nativePoints")
        trades, books = data.get("atmTradePairs"), data.get("atmBookPairs")
        label = f"{sym} {row['date']} {row.get('expiry', '')}"
        line = (f"{label} · {native}/{total} native minutes, {recovered} candle-only, "
                f"{unresolved} unresolved")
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
            # A broad coverage failure is distinct from an individual illiquid leg.
            if (not points or min(trades, books)*2 < max(points, total)
                    or max(trades, books) > points):
                alerts.append(f"{label} fewer than half of snapshots usable for paired trades or books. {line}")
        if unresolved > 0:
            print(f"::warning::{line}")
        lines.append(line)
    if lines:
        print("\n".join(lines))
        if os.environ.get("GITHUB_STEP_SUMMARY"):
            with open(os.environ["GITHUB_STEP_SUMMARY"], "a", encoding="utf-8") as report:
                report.write("\n### Public replay coverage by default expiry\n\n")
                report.writelines(f"- {line}\n" for line in lines)
    return alerts


def replay_audit(expected, receipts, saved, published):
    """Only a matching dated, verified session counts as published."""
    def catalog(rows):
        return {(r["symbol"], r["date"]): r for r in rows}
    local, live = catalog(saved), catalog(published)
    missing, stale, gaps = set(), set(), {}
    for group, symbols in GROUPS.items():
        for symbol in symbols:
            day = expected["BFO" if symbol == "SENSEX" else "NFO"].date().isoformat()
            entry = receipts[group].get(day, {})
            coverage = entry.get("coverage", {}).get(symbol)
            row = local.get((symbol, day), {})
            if (not entry.get("digest") or not coverage or symbol in entry.get("missing", [])
                    or symbol in entry.get("pendingDailyClose", []) or not row.get("sha256")
                    or row.get("points", 0) <= 0):
                missing.add((day, symbol))
                continue
            published_row = live.get((symbol, day), {})
            if any(published_row.get(k) != row.get(k) for k in ("sha256", "points", "first", "last", "coverage", "coverageByExpiry")):
                stale.add((day, symbol))
            if coverage["missingNativeRanges"]:
                gaps.setdefault(day, {})[symbol] = entry["digest"]
    return missing, stale, gaps


def credential_alerts(now, env):
    warnings = []
    token = env.get("UPSTOX_ANALYTICS_TOKEN", "").strip()
    if token:
        try:
            part = token.split(".")[1]
            # This is an expiry hint only. It never authenticates a request.
            expiry = datetime.fromtimestamp(int(json.loads(base64.urlsafe_b64decode(part + "==="))["exp"]), IST)
            if expiry <= now + timedelta(days=35):
                warnings.append("The Upstox recovery credential is expired or due for renewal within 35 days.")
        except (ValueError, TypeError, KeyError, IndexError, OSError, OverflowError):
            if not env.get("UPSTOX_EXPIRES_ON"):
                warnings.append("Upstox expiry unavailable. Set the UPSTOX_EXPIRES_ON repository variable.")
    for key, label in (("DRIVE_EXPIRES_ON", "Drive offline access"), ("UPSTOX_EXPIRES_ON", "Upstox")):
        if env.get(key):
            try:
                if date.fromisoformat(env[key]) <= now.date() + timedelta(days=35):
                    warnings.append(f"{label} needs renewal within 35 days.")
            except ValueError:
                warnings.append(f"Invalid {key} date.")
    return warnings


def probe_candles(day, today):
    """Check the same public index route used when the optional recovery secret is absent."""
    root = "https://api.upstox.com/v3/historical-candle/"
    key = "NSE_INDEX%7CNifty%2050/minutes/1"
    url = root + ("intraday/" + key if day == today else f"{key}/{day}/{day}")
    data = fetch(url)
    if data.get("status") != "success" or not any(
            isinstance(row, list) and len(row) == 7 and str(row[0]).startswith(str(day) + "T")
            for row in data.get("data", {}).get("candles", [])):
        raise ValueError("No dated index candles")
    print("Upstox returned dated NIFTY minute candles.")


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

    def start(name, since, cooldown, *args):
        if (repair and not (after_pages and name == PAGES)
                and name in running and due(running[name], now, since, cooldown)):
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
            errors.append(f"{label} could not be verified ({type(exc).__name__}).")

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
        since = snapshot_cutoff(now, sessions(day))
        if since:
            start(SNAPSHOTS, since, HOUR)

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
        if not os.environ.get("UPSTOX_ANALYTICS_TOKEN", "").strip():
            guard("Upstox candle access without an optional recovery token",
                  lambda: probe_candles(expected["NFO"].date(), now.date()))
        receipts = {group: watch.receipt(group) for group in GROUPS}
        backlog = {g: watch.import_backlog(rows, now.date()) for g, rows in receipts.items()}
        for group, days in backlog.items():
            if days:
                listed = ", ".join(str(day) for day in days[:8])
                alerts.append(f"{group} has {len(days)} outstanding older archive imports. "
                              f"Oldest dates {listed}. Check {group}-imports.json and the scheduled retry.")
        saved = watch.api("contents/replay/manifest.json?ref=backtest-session-data", raw=True)
        live = fetch("https://volatilitylab.in/backtest-data/replay/manifest.json")
        if live.get("pagesReplayBytes", 0) > 256 * 2**20:
            alerts.append("Pages replay exceeds 256 MiB. Check compression and monthly release storage.")
        missing, stale, gaps = replay_audit(expected, receipts, saved["sessions"], live["sessions"])
        alerts.extend(replay_quality(expected, live["sessions"], openings))
        if missing:
            alerts.append("Archive incomplete for " + ", ".join(d + " " + s for d, s in sorted(missing)))
            start(watch.ARCHIVE, now, 2 * HOUR, "-f", "day=" + min(missing)[0])
        elif any(backlog.values()) and (now.hour < 7 or now.hour >= 21):
            start(watch.ARCHIVE, now - 6 * HOUR, 6 * HOUR)
        if stale:
            alerts.append("Replay publication behind for " + ", ".join(d + " " + s for d, s in sorted(stale)))
            start(PAGES, now, HOUR)
        for day, sources in gaps.items():
            deadline = datetime.combine(date.fromisoformat(day) + timedelta(days=1), time(6), IST)
            if now < deadline or watch.RECOVERY not in running:
                continue
            key = watch.pass_name(day, sources, True)
            if not watch.has_receipt(key, running[watch.RECOVERY]):
                alerts.append(f"{day} historical candle check is overdue. Native gaps remain separately recorded.")
        print("Replay session checks:", len(missing), "missing,", len(stale), "unpublished.")
        report = Path(os.environ["RUNNER_TEMP"]) / "capture-health.json"
        if report.exists() and any(f.startswith(PUBLIC) for f in json.loads(report.read_bytes())):
            start(PAGES, now, HOUR)

    def backups():
        if os.environ.get("CLOUDFLARE_DISPATCH") != "true":
            history = watch.api("actions/workflows/capture-health.yml/runs?branch=master&event=workflow_dispatch&per_page=30")
            alerts.extend(scheduler_alerts(now, history["workflow_runs"]))

    start(DRIVE, now - HOUR, 50 * MINUTE)
    start(PAGES, page_cutoff(now), 40 * MINUTE)
    guard("Expiry schedule", market)
    guard("Post-close archive and publication", verify)
    guard("EOD option snapshots", eod_recovery)
    guard("Older candle recovery", archive_backlog)
    guard("Exchange calendar", lambda: alerts.extend(calendar_alerts(now, fetch("https://volatilitylab.in/exchange-calendar.json"))))
    guard("Cache and backup storage", storage)
    guard("Monthly replay releases", lambda: alerts.extend(release_alerts(watch.api("releases?per_page=3"))))
    guard("Independent scheduler", backups)
    guard("Website certificates and domain", lambda: alerts.extend(domain_alerts(now)))
    guard("GitHub API allowance", lambda: alerts.extend(api_budget()))
    alerts.extend(errors)
    Path(os.environ["RUNNER_TEMP"], "continuity.json").write_text(json.dumps(sorted(set(alerts))))
    print("\n".join(alerts) if alerts else "Production schedule, session and storage checks passed.")
    return int(bool(errors) or (bool(alerts) and not report_only))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--report-only", action="store_true", help="Leave findings to the owner issue step.")
    raise SystemExit(main(report_only=parser.parse_args().report_only))
