"""Archive Upstox one-minute candles for audited live-capture gaps after close."""

import argparse
from bisect import bisect_left
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
from datetime import date, datetime, timedelta
import gzip
from functools import partial
import hashlib
import json
import math
import os
from pathlib import Path
import re
from tempfile import TemporaryDirectory
import time
from urllib.parse import quote

import requests

from scripts.archive_watchdog import confirmed_holiday, covered_by_primary, dated_marker, history_deferred, pass_name
from scripts.import_replay_sessions import GROUPS, SNAPSHOT, atomic_bytes, encode, grid_digest, stamp, trading_periods
from scripts.rebuild_backtest_archive import IST, SPOT_TOKENS
from scripts.recover_session_candles import REQUEST_TIMES, WINDOW_LIMIT, WINDOW_SECONDS, throttle
from scripts.replay_capture_source import fetch_captures, session_sources

BASE = "https://api.upstox.com"
REQUEST_LIMIT = 1650
BATCH_SIZE = 8
FIELDS = ["start", "open", "high", "low", "close", "volume", "open_interest"]
# The two overnight incidents can have legacy "settled" receipts. Revisit
# only missing bars from those passes, never the recorded IV or valid bars.
RECHECK_DAYS = {"2026-12-16", "2026-12-17"}
EMPTY_CONFIRMATION = timedelta(minutes=30)


def previous_usage(completions, now, monotonic):
    """Conservatively place earlier runs' full budgets at their finish times."""
    ages = sorted(max(0, (now - datetime.fromisoformat(stamp)).total_seconds())
                  for stamp in completions)
    samples = []
    for age in ages:
        if age >= WINDOW_SECONDS or len(samples) == WINDOW_LIMIT:
            break
        samples.extend([monotonic - age] * min(REQUEST_LIMIT, WINDOW_LIMIT - len(samples)))
    return reversed(samples)


def minutes(day, ranges):
    result = set()
    for interval in ranges:
        first, _, last = interval.partition("–")
        at, end = (datetime.fromisoformat(f"{day}T{clock}:00+05:30") for clock in (first, last or first))
        if end < at:
            raise ValueError("Invalid coverage interval")
        while at <= end:
            result.add(at.strftime("%H:%M"))
            at += timedelta(minutes=1)
    return sorted(result)


def nearby_files(files, clocks):
    # Prefer complete chains. At a session boundary only one neighbour may exist.
    ordered = sorted((row for row in files if row["name"].endswith("_complete.json.gz")),
                     key=lambda r: r["name"]) or sorted(files, key=lambda r: r["name"])
    times = [SNAPSHOT.fullmatch(row["name"])[2] for row in ordered]
    by_clock = {}
    for clock in clocks:
        i = bisect_left(times, clock.replace(":", "") + "00")
        by_clock[clock] = ordered[max(0, i-1):i+1]
    return by_clock


def read_contracts(path, day, sym):
    with gzip.open(path, "rt", encoding="utf8") as src:
        packet = json.load(src)
    if packet["day"] != day or packet["provider"] != "Upstox" or packet["mode"] != "snapshot":
        raise ValueError("Wrong source capture for gap")
    contracts = {}
    for rec in packet["records"] + packet.get("option_only", {}).get("records", []):
        name, _, expiry = rec["label"].partition("|")
        if name != sym:
            continue
        if date.fromisoformat(expiry) < date.fromisoformat(day):
            raise ValueError("Capture contains an expired contract")
        for strike in rec["data"]:
            if strike["expiry"] != expiry or strike["underlying_key"] != SPOT_TOKENS[sym]:
                raise ValueError("Option identity differs from archived chain")
            for field, kind in (("call_options", "CE"), ("put_options", "PE")):
                leg = strike.get(field)
                if not leg:
                    continue
                key = leg["instrument_key"]
                segment = "BSE_FO" if sym == "SENSEX" else "NSE_FO"
                if not re.fullmatch(segment + r"\|\d+", key):
                    raise ValueError("Unexpected archived option instrument key")
                identity = {"expiry": expiry, "strike": strike["strike_price"], "kind": kind}
                if contracts.setdefault(key, identity) != identity:
                    raise ValueError("Conflicting archived instrument identities")
    return contracts


def plan(state, sym, day, clocks, files, reader):
    neighbours = nearby_files(files, clocks)
    selected = {row["name"]: row for rows in neighbours.values() for row in rows}
    instruments = state["instruments"]
    with TemporaryDirectory() as tmp:
        paths = fetch_captures(reader, day, tmp, list(selected.values()))
        by_name = {p.name: read_contracts(p, day, sym) for p in paths}
    scope = {}
    for clock, rows in neighbours.items():
        group = {SPOT_TOKENS[sym]: {"kind": "index"}}
        for row in rows:
            for key, identity in by_name[row["name"]].items():
                if group.setdefault(key, identity) != identity:
                    raise ValueError("Option identity changed between adjacent captures")
        for key, identity in group.items():
            item = instruments.setdefault(key, {"contract": identity, "bars": {}, "empty": []})
            if item["contract"] != identity:
                raise ValueError("Archived instrument key was reassigned in the session")
            scope.setdefault(key, []).append(clock)
    for key, item in instruments.items():
        item["wanted"] = scope.get(key, [])
        # A different inventory reopens unresolved work, retaining real bars.
        for field in ("retryEmptyAfter", "unverifiedMinutes", "awaitingHistory"):
            item.pop(field, None)
    state.pop("historyReady", None)
    state.pop("truncatedIndex", None)


def unmapped_minutes(instruments, clocks, expected):
    """An index and one mapped option cannot establish coverage of a chain."""
    if not expected:
        return sorted(clocks)
    groups = {}
    indices = set()
    for key, item in instruments.items():
        c = item["contract"]
        if c.get("kind") == "index":
            indices.update(item["wanted"])
            continue
        if item["wanted"]:
            groups.setdefault(tuple(item["wanted"]), set()).add((c["expiry"], c["strike"], c["kind"], key))
    checked = {}
    missing = []
    for clock in clocks:
        scope = tuple(g for g in groups if clock in g)
        if scope not in checked:
            rows = set().union(*(groups[g] for g in scope))
            checked[scope] = grid_digest(rows, {r[0] for r in rows}) == expected
        if clock not in indices or not checked[scope]:
            missing.append(clock)
    return sorted(missing)


def index_window(day, proof):
    """Minute-start observations in the dated index windows, excluding exchange breaks."""
    if not proof.get("periods"):
        return []
    periods = trading_periods([(stamp(s), stamp(e)) for s, e in proof["periods"]])
    result = []
    for start, end in periods:
        if (start.date().isoformat() != day or start.second or end.second
                or start.microsecond or end.microsecond):
            raise ValueError("Invalid history window")
        while start < end:
            result.append(start.strftime("%H:%M"))
            start += timedelta(minutes=1)
    return result


def expired(expiry, today):
    # After-close repairs target upcoming contracts only. A contract that
    # expires on the recovery date is not an upcoming expiry.
    return bool(expiry and date.fromisoformat(expiry) <= date.fromisoformat(today))


def endpoint(key, expiry, day, today):
    if expired(expiry, today):
        raise ValueError("Only upcoming option expiries are eligible for candle recovery")
    encoded = quote(key, safe="")
    if day == today:
        return f"{BASE}/v3/historical-candle/intraday/{encoded}/minutes/1"
    return f"{BASE}/v3/historical-candle/{encoded}/minutes/1/{day}/{day}"


def select_bars(rows, day, wanted):
    if not isinstance(rows, list):
        raise ValueError("Invalid candle response")
    selected = {}
    for row in rows:
        if not isinstance(row, list) or len(row) != 7 or not isinstance(row[0], str):
            raise ValueError("Invalid candle fields")
        start = stamp(row[0])
        if start.date().isoformat() != day or start.second or start.microsecond:
            raise ValueError("Unexpected candle timestamp")
        clock = start.strftime("%H:%M")
        if wanted is not None and clock not in wanted:
            continue
        if not all(type(v) in (int, float) and math.isfinite(v) for v in row[1:]):
            raise ValueError("Non-numeric candle values")
        op, high, low, close, volume, oi = row[1:]
        if not (0 < low <= min(op, close) <= max(op, close) <= high and volume >= 0 and oi >= 0):
            raise ValueError("Inconsistent broker candle")
        if selected.setdefault(clock, row) != row:
            raise ValueError("Conflicting candles for the same minute")
    return selected


def recovery_open(day, today, holiday=None):
    """A queued request must retain its original date and verified window after throttling."""
    current = datetime.now(IST)
    if current.date().isoformat() != today:
        return False
    if day == today:
        return (current.hour, current.minute) >= (16, 30)
    return not history_deferred(date.fromisoformat(day), current) or holiday == (day, today)


class WindowClosed(Exception):
    """Pause pending work without representing an unsent request as a broker failure."""


def download(key, item, day, today, wanted, *, holiday=None):
    throttle()
    # Waiting for a rolling limit can take longer than the remaining safe window.
    if not recovery_open(day, today, holiday):
        raise WindowClosed
    token = os.getenv("UPSTOX_ANALYTICS_TOKEN")
    headers = {"Authorization": "Bearer " + token} if token else {}
    response = requests.get(endpoint(key, item["contract"].get("expiry"), day, today),
                            headers=headers, timeout=(12, 25), allow_redirects=False)
    response.raise_for_status()
    if response.status_code != 200:
        raise ValueError("Unexpected broker response status")
    body = response.json()
    if not isinstance(body, dict) or body.get("status") != "success":
        raise ValueError("Unsuccessful broker response")
    rows = body["data"]["candles"]
    # A whole-day empty reply differs from a populated day with no trades
    # at the requested minutes. Never infer publication from HTTP status.
    if day != today and rows == []:
        return None
    # Keep the returned coverage boundary until recovery has examined it.
    # Only targeted bars will be written to the checkpoint.
    return select_bars(rows, day, wanted if day == today else None)


def save(path, state):
    atomic_bytes(path, gzip.compress(encode(state), compresslevel=5, mtime=0))


def pending(item, same_day):
    checked = set(item["bars"]) | set(item["empty"]) | set(item.get("skippedExpired", ()))
    # These minutes have exhausted the automated attempts. They are NOT
    # confirmed empty and prevent a checked receipt even when the queue drains.
    checked.update(item.get("unverifiedMinutes", ()))
    if same_day:
        checked.update(item.get("awaitingHistory", []))
    return set(item["wanted"]) - checked


def checkpoint_counts(items):
    """Partition each planned minute once. Retry exhaustion is not a candle."""
    totals = dict(planned=0, validated=0, pending=0, unverified=0, expired=0, empty=0)
    for item in items:
        wanted = set(item["wanted"])
        totals["planned"] += len(wanted)
        seen = set()
        for label, field in (("validated", "bars"), ("expired", "skippedExpired"),
                             ("unverified", "unverifiedMinutes"), ("empty", "empty")):
            subset = wanted.intersection(item.get(field, ()))
            if seen.intersection(subset):
                raise ValueError("Conflicting candle checkpoint evidence")
            seen.update(subset)
            totals[label] += len(subset)
        totals["pending"] += len(wanted - seen)
    return totals


def verify_checkpoint(state, filename):
    """Validate saved broker evidence before it can suppress work or earn a receipt."""
    day, symbol = state["day"], state["symbol"]
    if (symbol not in SPOT_TOKENS or date.fromisoformat(day).isoformat() != day
            or filename != f"{symbol}-{day}.json.gz" or state["source"] != "Upstox"
            or state["interval"] != "1 minute" or state["timeBasis"] != "bar start IST"
            or state["fields"] != FIELDS or type(state.get("historyReady", False)) is not bool):
        raise ValueError("Unexpected candle checkpoint identity")
    segment = "BSE_FO" if symbol == "SENSEX" else "NSE_FO"
    for key, item in state["instruments"].items():
        contract = item["contract"]
        if contract["kind"] == "index":
            if key != SPOT_TOKENS[symbol]:
                raise ValueError("Unexpected candle index")
        elif (contract["kind"] not in ("CE", "PE") or not re.fullmatch(segment + r"\|\d+", key)
              or type(contract["strike"]) not in (int, float) or not 0 < contract["strike"] < math.inf
              or date.fromisoformat(contract["expiry"]) < date.fromisoformat(day)):
            raise ValueError("Unexpected candle option")
        wanted = item["wanted"]
        if (len(set(wanted)) != len(wanted) or any(
                not re.fullmatch(r"(?:[01]\d|2[0-3]):[0-5]\d", t) for t in wanted)):
            raise ValueError("Invalid checkpoint minute list")
        bars = item["bars"]
        if select_bars(list(bars.values()), day, None) != bars:
            raise ValueError("Candle key differs from the returned minute")
    return checkpoint_counts(state["instruments"].values())


def skip_expired(state, today):
    """Retain previously downloaded bars and distinguish skips from broker empties."""
    skipped = 0
    for item in state["instruments"].values():
        if not expired(item["contract"].get("expiry"), today):
            continue
        # A retry for a no-longer-eligible option must not trigger another
        # dated index fetch. Older checkpoints may already carry the skip.
        item.pop("retryEmptyAfter", None)
        unresolved = pending(item, False)
        if unresolved:
            item["skippedExpired"] = sorted(set(item.get("skippedExpired", ())) | unresolved)
            item.pop("awaitingHistory", None)
            skipped += 1
    return skipped


def recover(state, path, today, pool, budget, blocked, deadline, write=save, phase="all", *,
            retry_cutoff=None, holiday=None):
    day = state["day"]
    failures = set()
    queue = []
    # A retry becoming due between the index and option phases must wait
    # for the next index check, even if the intervening work is lengthy.
    now = retry_cutoff or datetime.now(IST)
    if phase == "index" and day != today and any(
        item.get("retryEmptyAfter") and now >= datetime.fromisoformat(item["retryEmptyAfter"])
        and not expired(item["contract"].get("expiry"), today) and pending(item, False)
        for item in state["instruments"].values()
    ):
        # A second empty response only counts while the underlying's dated
        # history is still available. The check shares the request budget.
        state.pop("historyReady", None)
    for key, item in state["instruments"].items():
        is_index = item["contract"].get("kind") == "index"
        if phase != "all" and is_index != (phase == "index"):
            continue
        expiry = item["contract"].get("expiry")
        if expired(expiry, today):
            continue
        if phase in ("next_day", "later") and (expiry == next_expiry(today)) != (phase == "next_day"):
            continue
        wanted = pending(item, today == day)
        if item.get("retryEmptyAfter") and now < datetime.fromisoformat(item["retryEmptyAfter"]):
            continue
        if wanted or (is_index and day != today and phase == "index" and not state.get("historyReady")):
            queue.append((key, item, wanted))
    queue.sort(key=lambda row: row[1]["contract"].get("expiry", ""))
    request = partial(download, holiday=holiday) if holiday else download
    for i in range(0, len(queue), BATCH_SIZE):
        if budget[0] <= 0 or time.monotonic() >= deadline or "all" in blocked:
            break
        batch = queue[i:i + min(BATCH_SIZE, budget[0])]
        unavailable = 0
        jobs = [(pool.submit(request, k, v, day, today, w), v, w) for k, v, w in batch]
        budget[0] -= len(jobs)
        for job, item, wanted in jobs:
            try:
                bars = job.result()
            except WindowClosed:
                budget[0] += 1  # No HTTP request was sent. Leave throttle reservations conservative.
                blocked.update(("all", "window"))
                continue
            except (requests.RequestException, ValueError, KeyError, TypeError, OverflowError) as exc:
                response = getattr(exc, "response", None)
                code = response.status_code if response is not None else None
                failures.add(str(code or type(exc).__name__))
                if code in (401, 403, 429):
                    blocked.add("all")
                elif isinstance(exc, (requests.Timeout, requests.ConnectionError)) or code in range(500, 600):
                    unavailable += 1
                continue
            index = item["contract"].get("kind") == "index"
            if day != today and index:
                # Do not dispatch thousands of option requests on an early
                # partial index publication. Recheck the index before resuming.
                required = state.get("indexWindow")
                # Legacy checkpoints have no archived session proof. The
                # conservative close veto cannot qualify them for a receipt.
                if not bars or not set(required or ["15:29"]).issubset(bars):
                    state.pop("historyReady", None)
                    if item.get("retryEmptyAfter"):
                        state["truncatedIndex"] = True
                    else:
                        item["retryEmptyAfter"] = (datetime.now(IST) + EMPTY_CONFIRMATION).isoformat()
                    item["bars"].update({t: v for t, v in (bars or {}).items() if t in wanted})
                    continue
                state["historyReady"] = True
            received = {t: v for t, v in (bars or {}).items() if t in wanted}
            # A later request for this same instrument and historical date
            # can include bars absent on both prior attempts. Only take
            # validated bars from that request. Never queue another call.
            if day != today and bars:
                # Old "empty" markers do not prove that no trade occurred.
                # Use only exact bars already returned for this contract/date.
                eligible = (set(item["wanted"]) & bars.keys()) - set(item.get("skippedExpired", ()))
                eligible -= item["bars"].keys()
                for field in ("unverifiedMinutes", "empty"):
                    unknown = set(item.get(field, ()))
                    proved = unknown & eligible
                    if proved:
                        item[field] = sorted(unknown - proved)
                        received.update({t: bars[t] for t in proved})
            item["bars"].update(received)
            missing = wanted - received.keys()
            if today == day:
                if missing:
                    item["awaitingHistory"] = sorted(set(item.get("awaitingHistory", [])) | missing)
            else:
                # Even a populated day can be truncated or have an interior
                # hole. Never certify a no-trade minute from absence alone.
                if missing and not item.get("retryEmptyAfter"):
                    item["retryEmptyAfter"] = (datetime.now(IST) + EMPTY_CONFIRMATION).isoformat()
                    continue
                if missing:
                    item["unverifiedMinutes"] = sorted(set(item.get("unverifiedMinutes", ())) | missing)
                item.pop("retryEmptyAfter", None)
                item.pop("awaitingHistory", None)
        if unavailable == BATCH_SIZE:
            # Leave outstanding work for the next normal run instead of exhausting
            # the shared allowance on a provider-wide outage.
            blocked.add("all")
        if jobs and (i // BATCH_SIZE) % 16 == 15:
            write(path, state)
    return failures


def next_expiry(today):
    """The last evening to query a still-eligible contract with tomorrow's expiry."""
    return (date.fromisoformat(today) + timedelta(days=1)).isoformat()


class DriveCandles:
    """Persist only gap data in its own folder using the existing Drive writer."""

    def __init__(self, directory):
        from scripts.guarded_archive import GuardedArchive
        from scripts.archive_access import backup_credentials
        self.mirror = GuardedArchive(os.environ["DHAN_STAGING_FOLDER_ID"], directory, backup_credentials(),
                                  history_name="upstox-gap-candles")
        self.files = self.mirror._list_children(self.mirror.history_id)
        self.index = directory / "settled.json"
        self.restore(self.index)
        self.settled = json.loads(self.index.read_bytes()) if self.index.exists() else {}

    def allowed(self, path):
        if path.is_symlink() or path.parent.is_symlink():
            raise ValueError("Unexpected archive path")
        if path == self.index:
            return "application/json"
        name = re.fullmatch(r"([A-Z]+)-(\d{4}-\d{2}-\d{2})\.json\.gz", path.name)
        if (not name or name[1] not in SPOT_TOKENS or path.parent != self.index.parent / "gap-candles"
                or date.fromisoformat(name[2]).isoformat() != name[2]):
            raise ValueError("Unexpected archive path")
        return "application/gzip"

    def restore(self, path):
        self.allowed(path)
        item = self.files.get(path.name)
        if item:
            self.mirror._download_file(item["id"], path)
            if hashlib.md5(path.read_bytes(), usedforsecurity=False).hexdigest() != item["md5Checksum"]:
                raise ValueError("Drive candle checkpoint checksum mismatch")
            if path != self.index:
                verify_checkpoint(json.loads(gzip.decompress(path.read_bytes())), path.name)

    def upload(self, path, mime):
        if self.allowed(path) != mime:
            raise ValueError("Unexpected archive type")
        self.files[path.name] = self.mirror._upload_file(self.mirror.history_id, path, mime, children=self.files)

    def write(self, path, state):
        verify_checkpoint(state, path.name)
        self.allowed(path)
        save(path, state)
        self.upload(path, "application/gzip")

    def write_verified(self, path, state):
        """Reject a changed checkpoint and read back every supplemental write."""
        previous = self.files[path.name]
        self.files = self.mirror._list_children(self.mirror.history_id)
        if any(self.files.get(path.name, {}).get(k) != previous[k] for k in ("id", "md5Checksum", "modifiedTime")):
            raise ValueError("Checkpoint changed during review")
        self.write(path, state)
        expected = hashlib.sha256(path.read_bytes()).digest()
        self.restore(path)
        if hashlib.sha256(path.read_bytes()).digest() != expected:
            raise ValueError("Checkpoint read-back differs")

    def finished(self, path, signature):
        checksum = self.files.get(path.name, {}).get("md5Checksum")
        return bool(checksum and self.settled.get(path.name) == [signature, checksum])

    def finish(self, path, signature):
        self.settled[path.name] = [signature, self.files[path.name]["md5Checksum"]]
        atomic_bytes(self.index, encode(self.settled))
        self.upload(self.index, "application/json")


# Owner accepted only the 28 December plans and the 459 already expired
# option minutes. Never certify full coverage from an archival disposition.
REVIEW_DAY = "2026-12-28"
REVIEW_NAME = "upstox-checked-2026-12-28-6489c7bc277b472b1cf6-history-v5"
# Planned minutes, minimum original bars, expired skips, digest of the
# exact plan, index window, contracts, minutes and per-contract skips.
REVIEW_PLANS = {
    "SENSEX": (2589, 411, 0, "e39fe68361ddb6846d7e74d4ee00ecedde29d7315695f7bc9382fe82144af21e"),
    "FINNIFTY": (673, 96, 244, "22bcbce498374ed4853bc57f648558cbdc60aa5e5b7fedbf5514050e6036eb1b"),
    "MIDCPNIFTY": (987, 214, 215, "a7204e970d3d8ce03f0647f0070942db9f215cd5ac7f8a6d664cecc4f68d4713"),
}


def reviewed_checkpoint(state, symbol):
    size, original, skips, digest = REVIEW_PLANS[symbol]
    totals = verify_checkpoint(state, f"{symbol}-{REVIEW_DAY}.json.gz")
    items = state["instruments"]
    locked = [[key, v["contract"], v["wanted"], v.get("skippedExpired", [])]
              for key, v in sorted(items.items())]
    proof = json.dumps([state["plan"], state["indexWindow"], locked], sort_keys=True, separators=(",", ":"))
    if (hashlib.sha256(proof.encode()).hexdigest() != digest
            or state.get("historyReady") is not True or state.get("truncatedIndex")
            or state.get("minutesWithoutContractMap") or not state["indexWindow"]
            or totals["planned"] != size or totals["validated"] < original or totals["expired"] != skips
            or totals["empty"] or totals["pending"] or any(v.get("retryEmptyAfter") for v in items.values())):
        return False
    wanted = set(state["plan"][0])
    spot = items[SPOT_TOKENS[symbol]]
    return (bool(wanted) and wanted <= set(state["indexWindow"]) and set(spot["bars"]) == wanted
            and spot["contract"]["kind"] == "index"
            and all(not v.get("skippedExpired") or (v["contract"]["kind"] in ("CE", "PE")
                    and v["contract"]["expiry"] == "2026-12-29") for v in items.values()))


def reviewed_december(store, directory, name):
    """Read back at most three persisted files, after all pending work ended."""
    if name != REVIEW_NAME or not isinstance(store, DriveCandles):
        return False
    for symbol in REVIEW_PLANS:
        path = directory / "gap-candles" / f"{symbol}-{REVIEW_DAY}.json.gz"
        if path.name not in store.files or not path.is_file():
            return False
        expected = hashlib.sha256(path.read_bytes()).digest()
        store.restore(path)
        raw = path.read_bytes()
        if expected != hashlib.sha256(raw).digest() or not reviewed_checkpoint(
                json.loads(gzip.decompress(raw)), symbol):
            return False
    return True


def review_candidates(state, filename, signature, proof, today, directory):
    """Consider only previously unresolved bars with two independent identity checks."""
    totals = verify_checkpoint(state, filename)
    day, sym = state["day"], state["symbol"]
    items = state["instruments"]
    window = index_window(day, proof)
    wanted = signature[0]
    index = items[SPOT_TOKENS[sym]]
    if (day >= today or state.get("plan") != signature or not state.get("historyReady")
            or state.get("truncatedIndex") or not window or state.get("indexWindow") != window
            or not set(wanted) <= set(window) or not set(wanted) <= index["bars"].keys()
            or unmapped_minutes(items, wanted, proof.get("grid"))
            or totals["pending"] or totals["expired"] or totals["empty"]):
        raise ValueError("Late review requires a complete dated plan and verified index")
    candidates = []
    for key, item in items.items():
        missing = sorted(set(item.get("unverifiedMinutes", ())).intersection(item["wanted"]))
        contract = item["contract"]
        if not missing or contract["kind"] == "index" or expired(contract["expiry"], today):
            continue
        if (not set(missing) <= set(wanted)
                or directory.get(key) != [sym, contract["expiry"], contract["strike"], contract["kind"]]):
            continue
        # Start with contracts that traded at another requested minute, then
        # the closest strikes. Continue through every eligible key.
        distance = min(abs(contract["strike"] - index["bars"][m][4]) for m in missing)
        candidates.append((not bool(item["bars"]), contract["expiry"], distance, key, missing))
    return totals, [(key, missing) for *_, key, missing in sorted(candidates)]


def add_late_bars(item, missing, rows):
    rows = rows or {}
    if any(rows[t][1:] != bar[1:] for t, bar in item["bars"].items() if t in rows):
        raise ValueError("Previously recorded broker candle differs")
    proved = set(missing).intersection(rows)
    if proved:
        if not proved <= (set(item["unverifiedMinutes"]) & set(item["wanted"])) - item["bars"].keys():
            raise ValueError("Unexpected late candle")
        item["bars"].update({t: rows[t] for t in proved})
        item["unverifiedMinutes"] = sorted(set(item["unverifiedMinutes"]) - proved)
    return len(proved)


def late_review(directory, store, tasks, proofs, today, limit, deadline):
    """Owner-requested supplemental check. Never clear or restart the normal retry queue."""
    from scripts.contract_reference import seed_ids

    day = "2026-12-24"  # The only session covered by this independent immutable listing.
    if (sorted((d, g, s) for d, g, s, *_ in tasks) != [(day, "primary", s) for s in ("BANKNIFTY", "NIFTY")]
            or not recovery_open(day, today) or today <= day or not 2 <= limit <= REQUEST_LIMIT):
        raise ValueError("Late review outside the approved session, window or budget")
    ids = seed_ids()
    prepared = {}
    sources = {}
    for _, _, sym, wanted, _, digest in tasks:
        proof = proofs[day, sym]
        signature = [wanted, digest, hashlib.sha256(json.dumps(proof, sort_keys=True).encode()).hexdigest()]
        path = directory / "gap-candles" / f"{sym}-{day}.json.gz"
        store.restore(path)
        state = json.loads(gzip.decompress(path.read_bytes()))
        before, queue = review_candidates(state, path.name, signature, proof, today, ids)
        if not queue:
            raise ValueError("No eligible unresolved contracts for both indices")
        prepared[sym] = path, state, before, queue
        sources[sym] = digest

    calls = 0
    gains = dict.fromkeys(prepared, 0)
    active = dict.fromkeys(prepared, 0)
    tested = dict.fromkeys(prepared, 0)
    for sym, (_, state, _, _) in prepared.items():
        key = SPOT_TOKENS[sym]
        item = state["instruments"][key]
        bars = download(key, item, day, today, set(item["wanted"]))
        calls += 1
        if (not bars or not set(state["indexWindow"]) <= bars.keys()
                or any(bars[t][1:5] != item["bars"][t][1:5] for t in item["wanted"])):
            raise ValueError("Dated index confirmation failed")

    # Alternate across all eligible contracts. The cap and rolling throttle
    # apply to both indices together. A shortened review never retires a gap.
    work = [(sym, entries[i], False) for i in range(max(len(v[3]) for v in prepared.values()))
            for sym, (_, _, _, entries) in prepared.items() if i < len(entries)]
    planned = len(work)
    i = retries = 0
    with ThreadPoolExecutor(max_workers=BATCH_SIZE) as pool:
        while i < len(work) and calls < limit and time.monotonic() < deadline:
            jobs = []
            # Always finish the first pass before using any spare capacity.
            stop = min(i + BATCH_SIZE, i + limit - calls, planned if i < planned else len(work))
            for sym, (key, missing), retry in work[i:stop]:
                item = prepared[sym][1]["instruments"][key]
                jobs.append((sym, key, item, missing, retry, pool.submit(download, key, item, day, today, set(missing))))
                calls += 1
                retries += int(retry)
            unavailable = 0
            for sym, key, item, missing, retry, job in jobs:
                try:
                    rows = job.result()
                except requests.RequestException as exc:
                    code = exc.response.status_code if exc.response is not None else None
                    if not (isinstance(exc, (requests.Timeout, requests.ConnectionError)) or code in range(500, 600)):
                        raise RuntimeError(f"Historical API rejected the review ({code}).") from None
                    unavailable += 1
                    if not retry:
                        work.append((sym, (key, missing), True))
                    continue
                gains[sym] += add_late_bars(item, missing, rows)
                tested[sym] += 1
                active[sym] += int(bool(rows))
            i = stop
            if unavailable == BATCH_SIZE:
                raise RuntimeError("Historical service unavailable. Stopping the review.")
            if i % 200 == 0:
                print(f"Checked {sum(tested.values())} of {planned} eligible contracts.", flush=True)

    exhausted = all(tested[s] == len(v[3]) and active[s] and sum(len(t) for _, t in v[3]) == v[2]["unverified"]
                    for s, v in prepared.items())

    report = [f"Dated Upstox review {day}. {calls} instrument requests. {retries} transport retries. IV unchanged."]
    for sym, (path, state, before, queue) in sorted(prepared.items()):
        after = verify_checkpoint(state, path.name)
        if after != dict(before, validated=before["validated"] + gains[sym],
                         unverified=before["unverified"] - gains[sym]):
            raise ValueError("Checkpoint totals differ from verified additions")
        if gains[sym]:
            state["counts"] = dict(requestedInstrumentMinutes=after["planned"], brokerCandles=after["validated"],
                                   confirmedEmpty=0, unverifiedInstrumentMinutes=after["unverified"])
            store.write_verified(path, state)
        report.append(f"{day} {sym} · {after['planned']} planned instrument-minutes, "
                      f"{after['validated']} broker bars ({gains[sym]} added this run), "
                      f"0 pending, {after['unverified']} unverified after retries. "
                      f"{tested[sym]} of {len(queue)} eligible contracts checked, "
                      f"{active[sym]} returned dated bars.")
    # Only the standard full review can issue a checked receipt.
    if any(v[2]["unverified"] > gains[s] for s, v in prepared.items()):
        report.append(f"Evidence incomplete for {day}. No history certification.")
        if output := os.getenv("GITHUB_OUTPUT"):
            with open(output, "a", encoding="utf8") as out:
                suffix = "-archived" if exhausted else "-incomplete"
                print("partial=" + pass_name(day, sources, True) + suffix, file=out)
        if exhausted:
            report.append("Full contract review complete. Unreturned bars stay unknown and excluded.")
    print(*report, sep="\n\n", flush=True)
    if summary := os.getenv("GITHUB_STEP_SUMMARY"):
        with open(summary, "a", encoding="utf8") as out:
            print(*report, sep="\n\n", file=out)


def run(directory, explicit_day=None, request_limit=REQUEST_LIMIT, store=None, *, check_holiday=False,
        review_exhausted=False):
    now = datetime.now(IST)
    today = now.date().isoformat()
    holiday = None
    if check_holiday and not review_exhausted and explicit_day and request_limit > 4:
        # Recheck independently in the actual runner, including for a manual
        # dispatch. Both public calendar reads allow at most two attempts.
        if confirmed_holiday(date.fromisoformat(explicit_day), now):
            holiday = (explicit_day, today)
            request_limit -= 4
            print("Verified trading holiday on both exchanges. Dated recovery only. Four requests reserved.")
    deadline = time.monotonic() + (45 if REQUEST_TIMES else 20) * 60
    tasks = []
    proofs = {}
    latest_archive = None
    for group in GROUPS:
        receipts = directory / (group + "-imports.json")
        for day, receipt in json.loads(receipts.read_bytes()).items():
            if explicit_day and day != explicit_day or not receipt.get("digest"):
                continue
            date.fromisoformat(day)
            # A clean latest import still advances the backlog boundary.
            if latest_archive is None or day > latest_archive:
                latest_archive = day
            if not explicit_day and covered_by_primary(day, receipt):
                print(day, group, "Verified IV and books. Preserving Google gaps without proxy candles.")
                continue
            for sym, coverage in receipt.get("coverage", {}).items():
                if sym not in GROUPS[group]:
                    raise ValueError("Invalid symbol in collector receipt")
                wanted = minutes(day, coverage["missingNativeRanges"])
                if wanted:
                    proofs[day, sym] = receipt.get("recoveryProof", {}).get(sym, {})
                    tasks.append((day, group, sym, wanted, receipt["files"], receipt["digest"]))
    if review_exhausted:
        if explicit_day != "2026-12-24" or store is None:
            raise ValueError("Late review requires the exact authorized date and archive")
        return late_review(directory, store, tasks, proofs, today, request_limit, deadline)
    latest = max((task[0] for task in tasks), default=None)
    sources = {sym: digest for day, _, sym, _, _, digest in tasks if day == latest}
    unfinished = {(day, sym) for day, _, sym, *_ in tasks}
    incomplete = set()
    exhausted_options = set()
    inspected = set()
    checkpoints = {}
    latest_requested = False
    waiting_for_confirmation = set()
    budget, blocked, problems = [request_limit], set(), []
    with ExitStack() as stack, ThreadPoolExecutor(max_workers=BATCH_SIZE) as pool:
        readers, inventories = {}, {}
        # Inspect the dated checkpoints before a long chain can consume the
        # cap. This also removes exhausted older sessions from the retry queue.
        ordered = sorted(tasks, reverse=True)
        passes = [(task, "index") for task in ordered]
        # Protect tomorrow's contracts across *all* ready dates before any
        # longer chain. Keep intraday priority, then drain oldest dates first
        # so new imports cannot continually displace earlier historical work.
        options = sorted(ordered, key=lambda task: (task[0] != today, task[0]))
        passes.extend((task, phase) for phase in ("next_day", "later") for task in options)
        prepared, urgent = {}, set()
        for (day, group, sym, wanted, count, digest), phase in passes:
            if phase != "index" and (day, sym) not in prepared:
                continue
            if phase == "next_day" and (day, sym) not in urgent:
                continue
            if time.monotonic() >= deadline or "all" in blocked:
                break
            path = directory / "gap-candles" / f"{sym}-{day}.json.gz"
            signature = [wanted, digest]
            proof = proofs[day, sym]
            window = index_window(day, proof)
            if proof:
                signature.append(hashlib.sha256(json.dumps(proof, sort_keys=True).encode()).hexdigest())
            # Invalidate ambiguous same-day settlements without changing the plan or replaying saved bars.
            settlement = [*signature, dated_marker(day)] if proof else (
                [*signature, "history-v3"] if day in RECHECK_DAYS else signature)
            if day != today and store and store.finished(path, settlement):
                if not proof.get("grid") or not window:
                    incomplete.add((day, sym))
                unfinished.discard((day, sym))
                continue
            # Even at the cap, count already settled peers using the local receipt index.
            if budget[0] <= 0:
                continue
            if not recovery_open(day, today, holiday):
                print(f"{sym} {day}: recovery deferred outside the recovery window.")
                continue
            if store and phase == "index":
                store.restore(path)
            write = store.write if store else save
            state = json.loads(gzip.decompress(path.read_bytes())) if path.exists() else {
                "source": "Upstox", "day": day, "symbol": sym, "interval": "1 minute",
                "timeBasis": "bar start IST", "fields": FIELDS, "instruments": {},
            }
            replanned = state.get("plan") != signature
            if replanned:
                try:
                    if group not in readers:
                        readers.update(stack.enter_context(session_sources((group,))))
                    reader = readers[group]
                    if (day, group) not in inventories:
                        inventories[day, group] = reader.inventory(day, day).get(day, [])
                    files = inventories[day, group]
                    if len(files) != count:
                        raise ValueError("Drive inventory changed since the completeness check")
                    plan(state, sym, day, wanted, files, reader)
                except (OSError, RuntimeError, ValueError, KeyError, TypeError) as exc:
                    problems.append(f"{sym} {day}: contract mapping pending ({type(exc).__name__})")
                    continue
                state["plan"] = signature
            state["indexWindow"] = window
            unmapped_before = state.get("minutesWithoutContractMap")
            state["minutesWithoutContractMap"] = unmapped_minutes(
                state["instruments"], wanted, proof.get("grid") if window else None)
            if replanned:
                write(path, state)
            recheck = day in RECHECK_DAYS and state.get("historyVersion") != 3
            if recheck:
                state.pop("historyReady", None)
                for item in state["instruments"].values():
                    if item["empty"]:
                        item["unverifiedEmpty"] = sorted(set(item.get("unverifiedEmpty", ())) | set(item["empty"]))
                        item["empty"] = []
                state["historyVersion"] = 3
            stale_retry = any(v.get("retryEmptyAfter") and expired(v["contract"].get("expiry"), today)
                              for v in state["instruments"].values())
            skipped = skip_expired(state, today)
            if state.get("truncatedIndex"):
                incomplete.add((day, sym))
                unfinished.discard((day, sym))
                continue
            if skipped:
                print(f"{sym} {day}: skipped {skipped} expired contracts", flush=True)
            values = state["instruments"].values()
            prior_count = checkpoint_counts(values)
            before = budget[0]
            cutoff = datetime.now(IST) if phase == "index" else prepared[day, sym]
            failures = recover(state, path, today, pool, budget, blocked, deadline, write, phase,
                               retry_cutoff=cutoff, holiday=holiday)
            inspected.add((day, sym))
            first = checkpoints.get((day, sym), (prior_count,))[0]
            spot = [item for item in values if item["contract"]["kind"] == "index"]
            checkpoints[day, sym] = first, checkpoint_counts(values), checkpoint_counts(spot)
            unknown = sum(len(set(v["wanted"]).intersection(v.get("unverifiedMinutes", ()))) for v in values)
            unmapped = len(state.get("minutesWithoutContractMap", ()))
            excluded = sum(len(set(v["wanted"]).intersection(v.get("skippedExpired", ()))) for v in values)
            if skipped or stale_retry or recheck or budget[0] != before or unmapped_before != state["minutesWithoutContractMap"]:
                state["counts"] = {
                    "requestedInstrumentMinutes": sum(len(v["wanted"]) for v in values),
                    "brokerCandles": sum(len(set(v["wanted"]) & v["bars"].keys()) for v in values),
                    "confirmedEmpty": sum(len(set(v["wanted"]).intersection(v["empty"])) for v in values),
                }
                if excluded:
                    state["counts"]["skippedExpired"] = excluded
                    state["counts"]["requestedInstrumentMinutes"] -= excluded
                if unknown:
                    state["counts"]["unverifiedInstrumentMinutes"] = unknown
                if unmapped:
                    state["counts"]["unmappedMinutes"] = unmapped
                write(path, state)
            if failures:
                problems.append(f"{sym} {day}: {', '.join(sorted(failures))}")
            if phase == "index":
                if state.get("truncatedIndex"):
                    incomplete.add((day, sym))
                    unfinished.discard((day, sym))
                    print(f"::warning::{sym} {day}: dated index history truncated twice. Options deferred.")
                    continue
                if day != today and not state.get("historyReady") and any(
                    v["contract"].get("kind") == "index" for v in values
                ):
                    print(f"{sym} {day}: waiting for dated index history. Options deferred.")
                    continue
                if any(pending(v, today == day) for v in values):
                    prepared[day, sym] = cutoff
                    if any(v["contract"].get("expiry") == next_expiry(today)
                           and pending(v, day == today) for v in values):
                        urgent.add((day, sym))
            if not any(pending(v, today == day) for v in values):
                if unmapped or unknown or excluded or any(set(v["wanted"]).intersection(v["empty"]) for v in values):
                    incomplete.add((day, sym))
                    # Only a fully mapped dated pass with every index control and
                    # no untried options can end in a recorded option-only gap.
                    counts = checkpoints[day, sym][1]
                    underlying = checkpoints[day, sym][2]
                    if (store and day < today and state.get("historyReady") and window and proof.get("grid")
                            and not (unmapped or excluded or failures or counts["empty"] or counts["pending"])
                            and unknown and underlying["validated"] == underlying["planned"] == len(wanted)
                            and set(wanted) <= set(window) and counts["validated"] > underlying["validated"]):
                        exhausted_options.add((day, sym))
                    print(f"::warning::{sym} {day}: {unknown} instrument minutes unverified, "
                          f"{unmapped} minutes without contract mapping, {excluded} expired skips. No completion receipt.")
                elif store and day != today:
                    # Intraday responses alone cannot prove next-day history availability.
                    store.finish(path, settlement)
                unfinished.discard((day, sym))
                prepared.pop((day, sym), None)
            if budget[0] != before:
                latest_requested |= day == latest
                # Expired and exhausted options still block completion. They
                # cannot erase a saved retry on another contract. Require the
                # full dated index control and a delay on every pending option.
                control = checkpoints[day, sym][2]
                if (day == latest and day != today and phase != "index"
                        and (day, sym) in unfinished and state.get("historyReady") is True
                        and control["validated"] == control["planned"] == len(wanted)
                        and not (unmapped or failures)):
                    waiting = [v for v in values if pending(v, False)]
                    if waiting and all(
                            v["contract"].get("kind") in ("CE", "PE") and v.get("retryEmptyAfter")
                            and datetime.fromisoformat(v["retryEmptyAfter"]) > cutoff for v in waiting):
                        waiting_for_confirmation.add(sym)
                print(f"{sym} {day} ({phase}): {before-budget[0]} instrument requests", flush=True)
    report = f"Upstox gap candles: {request_limit-budget[0]} instrument requests. Destination: upstox-gap-candles."
    for (day, sym), (initial, final, spot) in sorted(checkpoints.items()):
        gain = final["validated"] - initial["validated"]
        report += (f"\n\n{day} {sym} · {final['planned']} planned instrument-minutes, "
                   f"{final['validated']} broker bars ({gain} added this run), "
                   f"{final['pending']} pending, {final['unverified']} unverified after retries, "
                   f"{final['expired']} expired skips, {final['empty']} legacy empty markers. IV unchanged. "
                   f"Index bars {spot['validated']}/{spot['planned']}. "
                   f"Option bars {final['validated']-spot['validated']}/{final['planned']-spot['planned']}.")
    remaining = {sym for day, sym in unfinished if day == latest}
    output = os.getenv("GITHUB_OUTPUT")
    if "window" in blocked:
        report += " Paused after the recovery window closed."
    if remaining:
        report += f" Pending for {latest}: {', '.join(sorted(remaining))}."
        # Progress is distinct from a completion or exhausted-retries receipt.
        # It never suppresses the next eligible watchdog attempt.
        # Exhausted peers cannot certify history, but do not invalidate
        # a capped checkpoint saved for other instruments on this date.
        exhausted = sorted(sym for day, sym in incomplete if day == latest)
        if exhausted:
            report += f" Incomplete for {latest}: {', '.join(exhausted)}. No history certification."
        confirming = remaining == waiting_for_confirmation and not exhausted
        if confirming:
            report += " Saved historical progress. Waiting for an independent retry. No history certification."
        if (latest and latest != today and output and not problems
                and latest_requested and (confirming or budget[0] <= 0 or "window" in blocked
                                          or time.monotonic() >= deadline)):
            with open(output, "a", encoding="utf8") as out:
                print("progress=" + pass_name(latest, sources, True) + "-progress", file=out)
    elif latest and any(day == latest for day, _ in incomplete):
        report += f" Evidence incomplete for {latest}. No history certification."
        if output and not problems:
            with open(output, "a", encoding="utf8") as out:
                terminal = all((day, sym) in exhausted_options for day, sym in incomplete if day == latest)
                name = pass_name(latest, sources, latest != today)
                if latest == REVIEW_DAY and latest < today:
                    terminal = reviewed_december(store, directory, name)
                    if terminal:
                        print("december=verified", file=out)
                        report += " Verified the dated archive including 459 expired skips. No full coverage claim."
                suffix = "-archived" if terminal else "-incomplete"
                print("partial=" + name + suffix, file=out)
    elif latest and output and not problems:
        name = pass_name(latest, sources, latest != today)
        with open(output, "a", encoding="utf8") as out:
            print(f"checked={name}", file=out)
    # A dated request cannot certify the rest of the archive. Keep the daily
    # receipt independent so completed latest sessions never need re-fetching.
    if not explicit_day:
        older = {key for key in unfinished if key[0] != latest_archive}
        # A cutoff or deferral leaves the remaining checkpoints unknown.
        # Keep the retry signal until all have been examined or settled.
        report += (f" Older symbol sessions pending: {len(older & inspected)}."
                   f" Older unassessed: {len(older - inspected)}."
                   f" Older incomplete: {sum(day != latest_archive for day, _ in incomplete)}.")
        if output:
            with open(output, "a", encoding="utf8") as out:
                print("backlog=" + ("pending" if older else "clear"), file=out)
    print(report, flush=True)
    if summary := os.getenv("GITHUB_STEP_SUMMARY"):
        with open(summary, "a", encoding="utf8") as out:
            print(report, *problems, sep="\n\n", file=out)
    if problems:
        raise RuntimeError("Broker requests pending for automatic retry: " + "; ".join(problems))


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--data", type=Path, required=True)
    cli.add_argument("--day", type=date.fromisoformat)
    cli.add_argument("--prior-runs", type=Path)
    args = cli.parse_args()
    if args.prior_runs:
        completed = json.loads(args.prior_runs.read_bytes())
        REQUEST_TIMES.extend(previous_usage(completed, datetime.now(IST), time.monotonic()))
        print(f"Reserved {len(REQUEST_TIMES)} requests from previous runs.", flush=True)
    run(args.data, args.day and args.day.isoformat(), store=DriveCandles(args.data), check_holiday=True,
        review_exhausted=os.getenv("LATE_REVIEW") == "true")
