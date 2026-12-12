"""Repair missed production runs and check private backup and published session receipts."""
import base64
from datetime import date, datetime, time, timedelta
import json
import os
from pathlib import Path
import subprocess

from scripts import archive_watchdog as watch
from scripts.check_capture_health import GROUPS, IST, MINUTE, PUBLIC, fetch, sessions, targets

PAGES = "pages.yml"
IV = "expiry-iv.yml"
DRIVE = "rolling-drive.yml"
ACTIVE = (PAGES, IV, DRIVE, watch.ARCHIVE, watch.RECOVERY)
HOUR = 60 * MINUTE


def command(name, *args):
    if name not in ACTIVE:
        raise ValueError("Workflow outside production allowlist")
    subprocess.run(["gh", "workflow", *args[:1], name, *args[1:]], check=True, timeout=35)


def enabled(name):
    if name not in ACTIVE:
        raise ValueError("Unexpected workflow")
    path = f"actions/workflows/{name}"
    state = watch.api(path)["state"]
    if state == "disabled_inactivity":
        command(name, "enable")
        state = watch.api(path)["state"]
    return state == "active"


def due(history, now, since, cooldown):
    if any(r["status"] != "completed" for r in history):
        return False
    for r in history:
        if datetime.fromisoformat(r["created_at"]) >= since and r["conclusion"] == "success":
            return False
        if datetime.fromisoformat(r["updated_at"]) >= now - cooldown:
            return False
    return True


def page_cutoff(now):
    # Normal runs have first chance. Never replay three old builds in a row.
    return max(t for offset in (0, 1) for h in (8, 17, 20)
               if (t := datetime.combine(now.date() - timedelta(days=offset), time(h, 30), IST)) <= now - 15 * MINUTE)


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
            if any(published_row.get(k) != row.get(k) for k in ("sha256", "points", "first", "last")):
                stale.add((day, symbol))
            if coverage["missingNativeRanges"]:
                gaps.setdefault(day, {})[symbol] = entry["digest"]
    return missing, stale, gaps


def credential_alerts(now, env):
    warnings = []
    if env.get("AUTH_WARNING") == "true":
        warnings.append("Cloudflare scheduler authorization expires within 35 days. Rotate the Worker secret.")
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


def main():
    now = datetime.now(IST)
    alerts = credential_alerts(now, os.environ)
    running = {}
    for name in ACTIVE:
        try:
            if enabled(name):
                running[name] = watch.runs(name)
            else:
                alerts.append(f"{name} is paused. Operator pauses are preserved.")
        except Exception as exc:
            alerts.append(f"Unable to verify {name} ({type(exc).__name__}).")

    def start(name, since, cooldown, *args):
        if name in running and due(running[name], now, since, cooldown):
            try:
                command(name, "run", "--ref", "master", *args)
                print("Dispatched", name)
                del running[name]
            except Exception as exc:
                alerts.append(f"Could not dispatch {name} ({type(exc).__name__}).")

    def guard(label, action):
        try:
            action()
        except Exception as exc:
            alerts.append(f"{label} could not be verified ({type(exc).__name__}).")

    def storage():
        used = watch.api("actions/cache/usage")["active_caches_size_in_bytes"]
        print("Actions cache MiB", round(used / 2**20))
        if used >= 8 * 2**30:
            alerts.append("Actions cache has reached 8 GiB. Verify durable checkpoints before eviction.")
        backups = watch.api("actions/artifacts?name=verified-publication-backup&per_page=10")["artifacts"]
        if not any(not a["expired"] and a["workflow_run"]["head_branch"] == "master" and
                   datetime.fromisoformat(a["created_at"]) > now - 36 * HOUR for a in backups):
            alerts.append("No verified Drive backup within 36 hours. Check the Pages backup step and Drive access.")

        builds = watch.runs(PAGES)
        last = next((r for r in builds if r["conclusion"] == "success"), None)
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

    def verify():
        _, expected = targets(now)
        if not os.environ.get("UPSTOX_ANALYTICS_TOKEN", "").strip():
            guard("Upstox candle access without an optional recovery token",
                  lambda: probe_candles(expected["NFO"].date(), now.date()))
        receipts = {group: watch.receipt(group) for group in GROUPS}
        saved = watch.api("contents/replay/manifest.json?ref=backtest-session-data", raw=True)
        live = fetch("https://volatilitylab.in/backtest-data/replay/manifest.json")
        missing, stale, gaps = replay_audit(expected, receipts, saved["sessions"], live["sessions"])
        if missing:
            alerts.append("Archive incomplete for " + ", ".join(d + " " + s for d, s in sorted(missing)))
            start(watch.ARCHIVE, now, 2 * HOUR, "-f", "day=" + min(missing)[0])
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
        history = watch.runs("capture-health.yml")
        if not any(r["display_title"].startswith("Cloudflare backup") and
                   datetime.fromisoformat(r["created_at"]) > now - 4 * HOUR for r in history):
            alerts.append("Cloudflare has not confirmed a dispatch in four hours. Check the Worker and its authorization.")

    start(DRIVE, now - HOUR, 50 * MINUTE)
    start(PAGES, page_cutoff(now), 40 * MINUTE)
    guard("Expiry schedule", market)
    guard("Post-close archive and publication", verify)
    guard("Cache and backup storage", storage)
    guard("Independent scheduler", backups)
    for name, history in running.items():
        if name in (PAGES, DRIVE, IV) and len(history) >= 2 and all(
                r["conclusion"] == "failure" for r in history[:2]):
            alerts.append(f"Consecutive {name} failures. Review the job logs.")
    Path(os.environ["RUNNER_TEMP"], "continuity.json").write_text(json.dumps(sorted(alerts)))
    print("\n".join(alerts) if alerts else "Production schedule, session and storage checks passed.")
    return int(bool(alerts))


if __name__ == "__main__":
    raise SystemExit(main())
