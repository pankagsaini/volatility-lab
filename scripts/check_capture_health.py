"""Check captures and deployed market data against dated NFO and BFO sessions."""

import argparse
import gzip
from math import isfinite
import os
import subprocess
import json
import re
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, time as clock, timedelta, timezone
from pathlib import Path
from urllib.request import Request, urlopen

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from scripts import publication_monitor as publication  # noqa: E402
from scripts.publication_monitor import PUBLIC  # noqa: E402
from scripts.snapshot_membership import UNDERLYINGS, active_chain_times  # noqa: E402
from volatility_lab.core.market_calendar import is_trading_day  # noqa: E402

IST = timezone(timedelta(hours=5, minutes=30))
MINUTE = timedelta(minutes=1)
LIVE_GRACE = 8 * MINUTE
GROUPS = {"primary": ("NIFTY", "BANKNIFTY"), "secondary": ("SENSEX", "FINNIFTY", "MIDCPNIFTY")}
EXCHANGES = ("BFO", "NFO")
RAW = "https://raw.githubusercontent.com/pankagsaini/volatility-lab/public-site/"


def timestamp(value):
    try:
        if isinstance(value, int) or (isinstance(value, str) and value.isdigit()):
            return datetime.fromtimestamp(int(value) / 1000, IST)
        instant = datetime.fromisoformat(value)
        return instant.astimezone(IST) if instant.tzinfo else None
    except (ValueError, TypeError, OSError, OverflowError):
        return None


def fetch(url):
    request = Request(url, headers={"User-Agent": "VolatilityLab/1.0", "Accept": "application/json",
                                    "Accept-Encoding": "gzip", "Cache-Control": "no-cache"})
    limit = 32_000_000

    def once():
        with urlopen(request, timeout=25) as response:
            source = gzip.GzipFile(fileobj=response) if response.headers.get("Content-Encoding") == "gzip" else response
            payload = source.read(limit + 1)
        if len(payload) > limit:
            raise ValueError("oversized JSON")
        value = json.loads(payload)
        if not isinstance(value, dict):
            raise ValueError("invalid JSON document")
        return value

    if url.startswith(RAW):
        return publication.read(url[len(RAW):], once)
    for attempt in range(2):
        try:
            return once()
        except (OSError, ValueError, EOFError):
            if attempt:
                raise
            time.sleep(2)


def sessions(day):
    result = fetch("https://api.upstox.com/v2/market/timings/" + day.isoformat())
    if result.get("status") != "success" or not isinstance(result.get("data"), list):
        raise ValueError("invalid exchange calendar")
    windows = {exchange: [] for exchange in EXCHANGES}
    for row in result["data"]:
        exchange = row["exchange"]
        if exchange in windows:
            start, end = timestamp(row["start_time"]), timestamp(row["end_time"])
            if not start or not end or start.date() != day or end.date() != day or start >= end:
                raise ValueError("invalid dated exchange session")
            windows[exchange].append((start, end))
    return windows


def publication_due(close):
    # Pages starts at 08:30, 17:30 and 20:30 IST. Allow 1h for source publication
    # and up to 2h for scheduling, artifact generation and CDN deployment.
    for day in (close.date(), close.date() + timedelta(days=1)):
        for hour in (8, 17, 20):
            slot = datetime.combine(day, clock(hour, 30), IST)
            if slot >= close + 60 * MINUTE:
                return slot + 120 * MINUTE


def targets(now, calendar=sessions):
    """Earliest acceptable live timestamp and last publication owed per exchange."""
    live, published = {}, {}
    for offset in range(21):
        hours = calendar(now.date() - timedelta(days=offset))
        for exchange, windows in hours.items():
            for start, end in sorted(windows, reverse=True):
                if now >= start + LIVE_GRACE:
                    live.setdefault(exchange, max(start, min(now, end) - LIVE_GRACE))
            if windows:
                close = max(end for _, end in windows)
                if now >= publication_due(close):
                    published.setdefault(exchange, close)
        if set(live) == set(published) == set(EXCHANGES):
            return live, published
    raise ValueError("no recent dated session")


def endpoints():
    config = ROOT / "volatility_lab/cloud/apps_script/sync_config.json"
    primary = json.loads(config.read_text(encoding="utf-8"))["web_app_url"]
    pilot_source = (ROOT / "docs/scripts/index-pilot.js").read_text(encoding="utf-8")
    secondary = re.search(r"const url = '(https://script\.google\.com/macros/s/[^']+/exec)'", pilot_source)[1]
    return {**{group + " " + action: relay + "?action=" + action
               for group, relay in (("primary", primary), ("secondary", secondary))
               for action in ("status", "latest")},
            **{name: RAW + name for name in PUBLIC},
            "repository": "https://api.github.com/repos/pankagsaini/volatility-lab"}


UNTRADED_IV = "has unavailable ATM IV on an untraded leg"
FIN_NOTICE = "secondary latest FINNIFTY " + UNTRADED_IV


def untraded_receipt(record, atm, expiry):
    """Only an intact, quoted FINNIFTY chain may explain an absent ATM Greek."""
    sides = ("call_options", "put_options")
    stamp = timestamp(record["chain_retrieved_at"])
    keys, missing = [], []
    for side in sides:
        leg = atm[side]
        key = leg.get("instrument_key")
        if not isinstance(key, str) or not re.fullmatch(r"NSE_FO\|[0-9]+", key):
            return None
        keys.append(key)
        iv = (leg.get("option_greeks") or {}).get("iv")
        md = leg.get("market_data") or {}
        if type(iv) in (float, int) and isfinite(iv) and iv > 0:
            missing.append(False)
        elif all(type(x) in (int, float) and x == 0 for x in (iv, md.get("ltp"), md.get("volume"))):
            missing.append(True)
        else:
            return None
    if not stamp or not any(missing) or len(set(keys)) != 2:
        return None
    # Do not classify a chain-wide outage, or reused contract IDs, as illiquidity.
    legs = [row.get(side) or {} for row in record["data"] for side in sides]
    if any(sum(leg.get("instrument_key") == key for leg in legs) != 1 for key in keys):
        return None
    for row in record["data"]:
        if row == atm:
            continue
        controls = [row.get(side) or {} for side in sides]
        values = [(leg.get("option_greeks") or {}).get("iv") for leg in controls]
        ids = [leg.get("instrument_key") for leg in controls]
        if (all(type(iv) in (int, float) and isfinite(iv) and iv > 0 for iv in values)
                and all(isinstance(k, str) and re.fullmatch(r"NSE_FO\|[0-9]+", k) for k in ids)
                and ids[0] != ids[1]):
            return {"slot": int(stamp.timestamp() // 60) * 60000, "expiry": expiry,
                    "strike": atm["strike_price"], "keys": keys, "missing": missing}
    return None


def quote_issue(report, symbol, expiry, stamp, evidence=None):
    """A fresh envelope does not prove that the spot or the option books advanced."""
    if symbol not in report["catalogue"]["indices"]:
        # Deliberate cash halt. The independently validated option-only receipt
        # is allowed for monitoring, never for a spot-based valuation.
        return None

    def positive(v):
        return type(v) in (int, float) and isfinite(v) and v > 0

    def recent(value, receipt):
        event = timestamp(value)
        return event and receipt and stamp - 2 * MINUTE <= event <= receipt <= stamp and event.date() == stamp.date()

    records = report["records"]
    quotes = [r for r in records if r["label"] == "quotes"]
    if len(quotes) != 1:
        return "has no unique spot receipt"
    spot = [q for q in quotes[0]["data"].values() if q.get("instrument_token") == UNDERLYINGS[symbol]]
    if (len(spot) != 1 or not positive(spot[0].get("last_price"))
            or not recent(spot[0].get("timestamp"), timestamp(quotes[0].get("retrieved_at")))):
        return "has a missing, stale or out-of-order spot quote"
    rec = next(r for r in records if r["label"] == f"{symbol}|{expiry}")
    # Match ExpiryChain.atmIndex. Infer spacing from this expiry's own grid,
    # since even the same index can list different steps in later months.
    level = rec["data"][0].get("underlying_spot_price")
    if not positive(level) or any(r.get("underlying_spot_price") != level for r in rec["data"]):
        return "has inconsistent chain spot prices"
    strikes = sorted(row["strike_price"] for row in rec["data"])
    if level not in strikes:
        if not strikes[0] < level < strikes[-1]:
            return "has a one-sided strike grid around spot"
        step = min(b - a for a, b in zip(strikes, strikes[1:]))
        above = next(i for i, strike in enumerate(strikes) if strike > level)
        if strikes[above] - strikes[above - 1] > step:
            return "is missing a strike in the ATM grid"
    atm = min(rec["data"], key=lambda x: (abs(x["strike_price"] - level), x["strike_price"]))
    sides = ("call_options", "put_options")
    keys = [(atm.get(side) or {}).get("instrument_key") for side in sides]
    if not all(isinstance(key, str) and key.strip() for key in keys) or keys[0].strip() == keys[1].strip():
        return "is missing an ATM option leg or has duplicate contract IDs"
    # Broker ATM IV is a two-sided observation. A book at another strike, or a
    # model estimate from this strike, cannot fill an absent broker observation.
    gap = None
    if not all(positive((atm[side].get("option_greeks") or {}).get("iv")) for side in sides):
        if symbol == "FINNIFTY":
            gap = untraded_receipt(rec, atm, expiry)
        if not gap:
            return "has missing or invalid ATM option leg IV"
    receipt = timestamp(rec["retrieved_at"])

    def usable(md):
        return (md.get("quote_source") == "Upstox /v2/market-quote/quotes"
                and recent(md.get("quote_timestamp"), receipt)
                and (not gap or int(timestamp(md["quote_timestamp"]).timestamp() // 60) * 60000 == gap["slot"])
                and all(positive(md.get(k)) for k in ("bid_price", "ask_price", "bid_qty", "ask_qty"))
                and md["ask_price"] > md["bid_price"])

    if (report.get("enrichment_status") == "failed"
            or (report.get("option_book_coverage") or {}).get(symbol, {}).get("usable_legs") == 0
            or not any(usable((row.get(k) or {}).get("market_data") or {}) for row in rec["data"] for k in sides)):
        return "has no usable timestamped option books on the front expiry"
    if gap:
        if evidence is not None:
            evidence.append(gap)
        return UNTRADED_IV
    return None


def check_snapshot(label, report, cutoffs, now, alerts, live=False, evidence=None):
    stamp = timestamp(report.get("retrieved_at"))
    secondary = report.get("feed") == "index-pilot"
    if (report.get("provider") != "Upstox" or report.get("mode") != "snapshot" or report.get("schema") != 1
            or any(secondary != (sym in GROUPS["secondary"]) for sym in cutoffs)
            or (not secondary and report.get("nfo_session_validated") is not True)
            or report.get("status") not in (("complete", "partial") if live and secondary else ("complete",))
            or not stamp or stamp > now or report.get("day") != stamp.date().isoformat()):
        alerts.append(f"{label} has no valid dated capture")
        return
    for symbol, cutoff in cutoffs.items():
        try:
            times = active_chain_times(report, symbol, stamp, allow_option_only=live and secondary)
            oldest = min(times.values())
            issue = quote_issue(report, symbol, min(times), stamp, evidence)
        except (AttributeError, KeyError, TypeError, ValueError, OverflowError):
            oldest = None
        if not oldest or oldest < cutoff:
            observed = oldest.strftime("%Y-%m-%d %H:%M IST") if oldest else "no usable chain for every listed expiry"
            alerts.append(f"{label} {symbol} has {observed}; expected {cutoff:%Y-%m-%d %H:%M} IST or later")
        elif issue:
            alerts.append(f"{label} {symbol} {issue}")


def closing_file_cutoff(close, now):
    """Only the exchange closing file can lag the first evening publication."""
    # Same final check as operations/d1-continuity/publication.mjs. Do not
    # postpone a missing file, older session, bad date or empty contracts.
    if close.date() == now.date() and now.time() < clock(22, 30):
        for offset in range(1, 22):
            prior = close - timedelta(days=offset)
            if is_trading_day(prior.date(), include_special=True):
                return prior
    return close


def assess(documents, now, live, published, *, awaiting=None, confirmed=()):
    alerts = []
    if "repository" in documents:
        size_kib = documents["repository"].get("size")
        if type(size_kib) is not int or size_kib < 0:
            alerts.append("GitHub repository storage usage could not be verified")
        elif size_kib * 1024 >= 750_000_000:
            alerts.append(f"GitHub reports {size_kib / 1024:.0f} MiB in the repository. Review replay storage growth.")
    for group, symbols in GROUPS.items():
        status = documents.get(group + " status")
        if status is not None:
            if group == "primary":
                triggers = status.get("triggers") or []
                configured = (status.get("mode") == "intraday" and str(status.get("interval")) == "1"
                              and isinstance(triggers, list) and len(triggers) == 2
                              and all(t in triggers for t in ("scheduledCapture", "scheduledWatchdog")))
                write_stamp = timestamp(status.get("last_snapshot_at_ms"))
            else:
                configured = (status.get("minute_schedule") == "enabled" and status.get("watchdog_installed") is True
                              and type(status.get("cadence_minutes")) is int and status["cadence_minutes"] == 1
                              and status.get("archive_folder_ready") is True)
                writer = status.get("last_archive_writer") or {}
                if status.get("primary_archive_configured") is not True or writer.get("writer") != "primary":
                    alerts.append("secondary captures do not have a confirmed primary Drive writer")
                write_stamp = timestamp(writer.get("at"))
            if not configured:
                alerts.append(f"{group} minute capture or recovery trigger is unavailable")
            limit, used = status.get("runtime_limit_minutes"), status.get("runtime_used_ms")
            if type(limit) is not int or limit != 85 or type(used) is not int or used < 0:
                alerts.append(f"{group} collector runtime budget is unverified")
            elif used >= (limit - 5) * 60000:
                alerts.append(f"{group} collector has reached the five-minute runtime reserve")
            beat = timestamp(status.get("watchdog_at_ms"))
            if not beat or not now - 100 * MINUTE <= beat <= now + MINUTE:
                alerts.append(f"{group} watchdog has no recent execution receipt")
            if status.get("archive_storage") != "ok":
                alerts.append(f"{group} archive storage is low or unverified")
        exchanges = {s: "BFO" if s == "SENSEX" else "NFO" for s in symbols}
        if not live:
            continue
        deadlines = {s: live[ex] for s, ex in exchanges.items()}
        if status is not None and (not write_stamp or write_stamp < max(deadlines.values()) or write_stamp > now + MINUTE):
            alerts.append(f"{group} archive writer has no fresh receipt")
        latest_evidence, published_evidence = [], []
        latest = documents.get(group + " latest")
        if latest is not None:
            # A mixed-exchange report contains only instruments still capturing if
            # one market is closed. Use its own per-symbol last report in that case.
            stamp = timestamp(latest.get("retrieved_at"))
            cutoffs = dict(deadlines)
            for sym, lower in deadlines.items():
                if group == "secondary" and stamp and lower < max(deadlines.values()) and stamp > lower + LIVE_GRACE + MINUTE:
                    saved = documents.get("last " + sym)
                    if saved is not None:
                        check_snapshot("secondary last", saved, {sym: lower}, now, alerts, live=True)
                        del cutoffs[sym]
            check_snapshot(group + " latest", latest, cutoffs, now, alerts, live=True, evidence=latest_evidence)
        fallback = PUBLIC[0 if group == "primary" else 1]
        if documents.get(fallback) is not None:
            # These files require a complete group snapshot. On a split-session
            # day only the common session can be represented by one complete file.
            due = min(published[ex] for ex in exchanges.values())
            check_snapshot(fallback, documents[fallback], {s: due - 30 * MINUTE for s in symbols}, now, alerts,
                           evidence=published_evidence)
            # Pages can publish the sealed Cloudflare close or the Google copy.
            # Their envelope times differ. Require the independently validated
            # minute, expiry, strike, leg IDs and missing sides to agree.
            copied = fallback + " FINNIFTY " + UNTRADED_IV
            if (group == "secondary" and FIN_NOTICE in alerts and copied in alerts
                    and len(latest_evidence) == 1 and published_evidence == latest_evidence):
                if FIN_NOTICE in confirmed:
                    alerts.remove(copied)
                # Before the next session there is no same-day static read.
                # Require a sealed Cloudflare close and a separate Google close
                # at the exact last session minute. Two Google copies cannot qualify.
                elif (published["NFO"].date() < now.date() and live["NFO"] + LIVE_GRACE == published["NFO"]
                      and latest_evidence[0]["slot"] == int(published["NFO"].timestamp()) * 1000
                      and latest.get("status") == "complete" and latest.get("capture_slot") == "close"
                      and latest.get("capture_source") in (None, "Google")
                      and documents[fallback].get("capture_source") == "Cloudflare"
                      and documents[fallback].get("capture_slot") == "close"):
                    print("::notice::FINNIFTY untraded ATM leg confirmed by both archived closes. Gap preserved.")
                    alerts.remove(copied)
                    alerts.remove(FIN_NOTICE)
        for sym, ex in exchanges.items():
            name = "live_state.json" if group == "primary" else "index-research.json"
            if documents.get(name) is not None:
                doc = documents[name]
                forecast = (doc.get("forecasts", {}).get(sym, {}) if group == "primary"
                            else doc.get("indices", {}).get(sym, {}).get("forecast", {}))
                check_day(name, sym, forecast.get("training_through"), published[ex], now, alerts)
            if documents.get("eod-chains.json") is not None:
                entry = documents["eod-chains.json"].get("indices", {}).get(sym, {})
                close = published[ex]
                cutoff = closing_file_cutoff(close, now)
                observed = entry.get("day")
                if cutoff != close and observed == cutoff.date().isoformat() and entry.get("contracts"):
                    if awaiting is not None:
                        awaiting.append(sym)
                else:
                    check_day("eod-chains.json", sym, observed, close, now, alerts)
                    if observed == close.date().isoformat() and timestamp(entry.get("as_of")) != close:
                        alerts.append(f"eod-chains.json {sym} has an unverified closing time")
                if not entry.get("contracts"):
                    alerts.append(f"eod-chains.json {sym} has no contracts")
    return alerts


def check_day(name, symbol, value, expected, now, alerts):
    try:
        observed = date.fromisoformat(value)
    except (ValueError, TypeError):
        observed = None
    if not observed or not expected.date() <= observed <= now.date():
        alerts.append(f"{name} {symbol} is dated {observed or 'unknown'}; expected {expected:%Y-%m-%d} or later")


def read_document(name, url):
    # Public runner IPs share a small anonymous GitHub request budget.
    # Keep credentials in gh and never pass them to broker, Drive or dashboard URLs.
    if name == "repository" and os.environ.get("GH_TOKEN"):
        try:
            size = subprocess.check_output(
                ["gh", "api", "repos/pankagsaini/volatility-lab", "--jq", ".size"],
                timeout=25, stderr=subprocess.DEVNULL)
            return {"size": int(size)}
        except (subprocess.SubprocessError, OSError, ValueError):
            pass
    return fetch(url)


def delivery_checks(documents, now, live, confirmed=None):
    """Check public files. Only a minute boundary may require a second group read."""
    if not all(ex in live and live[ex].date() == now.date() for ex in EXCHANGES):
        return []
    listing, research = {}, {}
    for group, symbols in GROUPS.items():
        latest = documents.get(group + " latest", {})
        metadata = latest.get("catalogue", {}).get("indices", {})
        for symbol in symbols:
            listing[symbol] = metadata.get(symbol, {})
            if group == "secondary":
                published = documents.get("index-research.json", {}).get("indices", {}).get(symbol, {})
                research[symbol] = {key: published[key] for key in ("contracts", "listing_day") if key in published}
    # Check both paths in the same invocation. Only an independently fresh,
    # complete Google sample can justify waiting for a static asset switch.
    backup, no_trade = {}, None
    for group, symbols in GROUPS.items():
        snapshot = documents.get(group + " latest") or {}
        flags = []
        limits = {s: (live["BFO" if s == "SENSEX" else "NFO"] + LIVE_GRACE - 2 * MINUTE)
                  .replace(second=0, microsecond=0) for s in symbols}
        evidence = []
        check_snapshot(group, snapshot, limits, now, flags, live=True, evidence=evidence)
        if (confirmed is not None and group == "secondary" and len(evidence) == 1
                and flags == ["secondary FINNIFTY " + UNTRADED_IV]
                and snapshot.get("status") == "complete" and all(s in snapshot["catalogue"]["indices"] for s in symbols)):
            no_trade = evidence[0]
        backup[group] = not flags and all(s in snapshot.get("catalogue", {}).get("indices", {}) for s in symbols)
    context = {"listing": listing, "research": {"indices": research}, "backup": backup, "verifyPairs": True, "noTrade": no_trade,
               "due": {k: int((v + LIVE_GRACE).timestamp() * 1000) for k, v in live.items()}}
    result = subprocess.check_output(
        ["node", str(ROOT / "scripts/check_static_feed.cjs")], input=json.dumps(context).encode(),
        env={k: os.environ[k] for k in ("PATH", "SystemRoot") if k in os.environ},
        timeout=20, stderr=subprocess.DEVNULL)
    failed = json.loads(result)
    if not isinstance(failed, list) or len(failed) > len(GROUPS):
        raise ValueError("Invalid delivery check")
    messages = []
    for entry in failed:
        if not isinstance(entry, list) or len(entry) != 2 or entry[0] not in GROUPS:
            raise ValueError("Invalid delivery check")
        group, reason = entry
        if group == "secondary" and reason == "untraded" and no_trade and confirmed is not None:
            confirmed.add(FIN_NOTICE)
            continue
        if reason not in ("HTTP", "origin", "payload", "overdue", "mixed", "validation", "transport", "IV"):
            if not isinstance(reason, str) or not re.fullmatch(r"HTTP [1-5][0-9]{2}", reason):
                raise ValueError("Invalid delivery check")
        if backup[group]:
            messages.append(f"Cloudflare public feed failed for {group} ({reason}). Google backup verified.")
        else:
            messages.append(f"Urgent · Cloudflare public feed failed for {group} ({reason}) "
                            "and a current Google backup could not be verified. Check both capture paths now.")
    return messages


def run(*, errors=None, awaiting=None):
    now = datetime.now(IST)
    urls = endpoints()
    errors = [] if errors is None else errors
    documents = {}
    interrupted = False
    with ThreadPoolExecutor(max_workers=len(urls) + 1) as pool:
        jobs = {name: pool.submit(read_document, name, url) for name, url in urls.items()}
        timing = pool.submit(targets, now)
        try:
            live, published = timing.result()
        except Exception as exc:
            live, published = {}, {}
            errors.append(f"Exchange session timings unavailable ({publication.diagnostic(exc)})")
        if live and live["BFO"] != live["NFO"]:
            for sym in GROUPS["secondary"]:
                if live["BFO" if sym == "SENSEX" else "NFO"] < max(live.values()):
                    jobs["last " + sym] = pool.submit(fetch, urls["secondary latest"].split("?")[0] + "?action=last&symbol=" + sym)
        for name, job in jobs.items():
            try:
                documents[name] = job.result()
            except Exception as exc:
                if name in PUBLIC and publication.defer(exc):
                    interrupted = True
                else:
                    errors.append(f"{name} unreadable ({publication.diagnostic(exc)})")
    confirmed = set()
    try:
        delivery = delivery_checks(documents, datetime.now(IST), live, confirmed)
    except Exception as exc:
        confirmed.clear()
        errors.append(f"Public feed validation could not run ({type(exc).__name__})")
        delivery = []
    # A broker capture can finish while the requests are in flight.
    findings = assess(documents, datetime.now(IST), live, published, awaiting=awaiting, confirmed=confirmed)
    if confirmed and FIN_NOTICE in findings:
        print("::notice::FINNIFTY ATM IV unavailable. Both feeds report the same untraded contract. Gap preserved.")
        findings.remove(FIN_NOTICE)
    result = sorted(errors + delivery + findings)
    if (not interrupted and not result and not awaiting and os.getenv("RUNNER_TEMP")
            and now.date() == date(2026, 12, 28) and now.hour >= 22):
        # Reuse the observations already in memory. A missing review receipt
        # blocks the freeze only and cannot change collector incident handling.
        try:
            from scripts.freeze_review import save_health
            save_health(documents, now, published, Path(os.environ["RUNNER_TEMP"]))
        except Exception:
            print("::warning::Could not verify the dated freeze receipt.")
    return result


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--report", type=Path)
    parser.add_argument("--report-only", action="store_true", help="Leave findings to the owner issue step.")
    args = parser.parse_args(argv)
    if args.report_only and not args.report:
        parser.error("--report-only requires --report")
    errors, awaiting = [], []
    try:
        failures = run(errors=errors, awaiting=awaiting)
    except Exception as error:
        errors.append(f"Capture health check could not complete ({type(error).__name__})")
        failures = errors
    if args.report:
        args.report.write_text(json.dumps(failures), encoding="utf-8")
        # Keep automatic refresh independent from paging the owner.
        args.report.with_suffix(".pending.json").write_text(json.dumps(awaiting), encoding="utf-8")
        now = datetime.now(IST)
        if date(2026, 12, 27) <= now.date() <= date(2026, 12, 29) and os.getenv("GITHUB_OUTPUT"):
            try:
                from scripts.freeze_review import window
                if window(now):
                    with Path(os.environ["GITHUB_OUTPUT"]).open("a", encoding="utf-8") as output:
                        print("freeze_review=due", file=output)
            except Exception:
                print("::warning::Dated freeze review unavailable. Keep the freeze on hold.")
    if awaiting:
        print("Waiting for exchange closing data. Standard refresh still eligible for", ", ".join(awaiting))
    if failures:
        print("\n".join(failures))
    elif not awaiting:
        print("No other capture or publication findings.")
    return int(bool(errors) or (bool(failures) and not args.report_only))


if __name__ == "__main__":
    raise SystemExit(main())
