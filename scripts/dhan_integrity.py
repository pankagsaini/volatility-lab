"""Offline classification and explicitly planned daily repairs for Dhan's archived seed."""

from collections import Counter, defaultdict
from concurrent.futures import ProcessPoolExecutor
from datetime import date, timedelta
import hashlib
import base64
import json
import os
import re
import shutil
import zlib
from tempfile import TemporaryDirectory
from pathlib import Path
import zipfile

import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import dhan_options_downloader as worker

BLOCK_MINUTES = 15
EPOCH = date(1970, 1, 1)
SCHEMA = "dhan-targeted-repair-v1"


def file_sha(path):
    with path.open("rb") as stream:
        h = hashlib.sha256()
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            h.update(chunk)
        return h.hexdigest()


def clock_masks(times):
    """One bit per minute of each actual IST calendar date, including special sessions."""
    days = defaultdict(int)
    for ts in times:
        day, minute = divmod((ts + 19800) // 60, 1440)
        days[day] |= 1 << minute
    return days


def long_runs(mask):
    starts = mask
    for shift in range(1, BLOCK_MINUTES):
        starts &= mask >> shift
    runs = starts
    for shift in range(1, BLOCK_MINUTES):
        runs |= starts << shift
    return runs


def classify(spot, members):
    """Use traded candles from at least two adjacent strikes in the same expiry and side."""
    days = sorted(spot)
    union = defaultdict(int)
    offsets = {}
    for key, row in members.items():
        for day, mask in row["present"].items():
            union[day] |= mask
        req = row["request"]
        offsets[key] = (req["expiryFlag"], req["expiryCode"], req["drvOptionType"], int(req["strike"][3:] or "0"))
    common = {day: mask & ~union[day] for day, mask in spot.items()}
    targets = {}
    counts = Counter(series_specific_missing_minutes=0, recoverable_block_minutes=0, invalid_iv_rows=0)
    counts["shared_spot_minutes"] = sum(mask.bit_count() for mask in common.values())
    counts["option_only_minutes"] = sum((mask & ~spot.get(d, 0)).bit_count() for d, mask in union.items())
    for key, row in members.items():
        group = offsets[key]
        siblings = [
            members[k]["traded"] for k, g in offsets.items() if g[:3] == group[:3] and 0 < abs(g[3] - group[3]) <= 2
        ]
        # Full-day holes are actionable if the same selector traded densely on an
        # adjacent observed date. Never infer a missing far expiry from peers alone.
        dense = [
            2 * (row["traded"].get(d, 0) & spot[d]).bit_count() >= (spot[d] & union[d]).bit_count() > 0 for d in days
        ]
        for i, day in enumerate(days):
            missing = spot[day] & union[day] & ~row["present"].get(day, 0)
            counts["series_specific_missing_minutes"] += missing.bit_count()
            whole_day = not row["present"].get(day)
            near_atm_outage = whole_day and group[1] == 1 and abs(group[3]) <= 1
            if not missing or not (near_atm_outage or any(dense[max(0, i - 1) : i + 2])):
                continue
            one = two = 0
            for sibling in siblings:
                peer = sibling.get(day, 0)
                two |= one & peer
                one |= peer
            block = long_runs(missing & two)
            if whole_day and two & spot[day]:
                block |= missing & two
            if block:
                targets.setdefault(key, []).append(str(EPOCH + timedelta(days=day)))
                counts["recoverable_block_minutes"] += block.bit_count()
        counts["invalid_iv_rows"] += row["invalid_iv"]
    counts["illiquid_missing_minutes"] = counts["series_specific_missing_minutes"] - counts["recoverable_block_minutes"]
    return targets, dict(counts)


def cached_day(cache, endpoint, request, day):
    wire = worker.daily_request(request, day)
    path = cache / (worker.digest(json.dumps(wire, sort_keys=True).encode()) + ".json")
    if not path.is_file():
        return False
    try:
        saved = json.loads(path.read_bytes())
        if not isinstance(saved.get("payload"), str):
            return False
        raw = saved["payload"].encode()
        if worker.digest(raw) != saved["sha256"]:
            return False
        entry = json.loads(raw)
        if entry["request"] != wire:
            return False
        worker.measure(entry["response"], endpoint, wire)
        return True
    except worker.DATA_ERRORS:
        return False


def answered_days(item, req, endpoint, start, stop):
    if "original_response" in item:
        worker.measure(item["original_response"], endpoint, req)
    done = set()
    for entry in item.get("quality_responses", []):
        wire = entry["request"]
        day = wire["fromDate"][:10]
        if not start <= day < stop or not worker.same_request(wire, worker.daily_request(req, day)) or day in done:
            raise ValueError("Invalid embedded daily selector")
        worker.measure(entry["response"], endpoint, wire)
        done.add(day)
    for entry in item.get("source_responses", []):
        wire = entry["request"]
        day = wire["fromDate"][:10]
        expected = dict(req, fromDate=wire["fromDate"], toDate=wire["toDate"])
        if not start <= day < stop or wire["toDate"][:10] > stop or not worker.same_request(wire, expected):
            raise ValueError("Invalid source receipt selector")
        worker.measure(entry["response"], endpoint, wire)
        if worker.same_request(wire, worker.daily_request(req, day)):
            done.add(day)
    return done


def audit_window(path):
    symbol, start, stop = path.stem.split("_")
    scope = list(worker.series(symbol, date.fromisoformat(start), date.fromisoformat(stop), False))
    before = file_sha(path)
    cache = path.with_name(path.stem + ".integrity.in-progress")
    members, damaged, embedded, requests = {}, {}, {}, {}
    source_rows = option_rows = 0
    with zipfile.ZipFile(path) as archive:
        manifest = json.loads(archive.read("manifest.json"))
        expected = {k for k, _, _ in scope}
        names = archive.namelist()
        if (
            manifest["plan_hash"] != worker.digest(json.dumps([worker.VERSION, scope], sort_keys=True).encode())
            or set(manifest["sha256"]) != expected
            or set(manifest["coverage"]) != expected
            or len(set(names)) != len(names)
            or set(names) - {"manifest.json", *(k + ".json" for k in expected)}
        ):
            raise ValueError(f"Untrusted archive plan or manifest in {path.name}")
        for key, endpoint, req in scope:
            requests[key] = (endpoint, req)
            try:
                raw = archive.read(key + ".json")
                if worker.digest(raw) != manifest["sha256"][key]:
                    raise ValueError("SHA-256 mismatch")
                item = json.loads(raw)
                if (item["provider"], item["endpoint"], item["request"]) != ("Dhan", endpoint, req):
                    raise ValueError("Selector or provider mismatch")
                candles, _ = worker.normalize_candles(item["response"], endpoint, req)
                stats = worker.measure_candles(candles, endpoint, req)
            except (*worker.DATA_ERRORS, EOFError, zlib.error) as exc:
                if key == "spot":
                    dates = manifest["coverage"]["spot"]["dates"]
                    if not dates or any(not start <= d < stop for d in dates):
                        raise ValueError(f"{path.name}: missing trusted dates for spot recovery") from exc
                    # Recover the reference first. Never infer clocks from the broken member.
                    spot = {(date.fromisoformat(d) - EPOCH).days: 0 for d in dates}
                damaged[key] = type(exc).__name__
                continue
            if any(manifest["coverage"][key].get(k) != v for k, v in stats.items()):
                raise ValueError(f"{path.name}/{key}: manifest counts differ from verified candles")
            try:
                embedded[key] = answered_days(item, req, endpoint, start, stop)
            except worker.DATA_ERRORS as exc:
                raise ValueError(f"{path.name}/{key}: inconsistent supplemental receipt: {exc}") from exc
            times = candles["timestamp"]
            source_rows += len(times)
            if key == "spot":
                if not times:
                    raise ValueError(f"{path.name}: empty spot reference")
                spot = clock_masks(times)
                continue
            option_rows += len(times)
            traded = (
                ts
                for ts, op, hi, lo, cl, volume, strike in zip(
                    times, *(candles[f] for f in ("open", "high", "low", "close", "volume", "strike"))
                )
                if None not in (op, hi, lo, cl, volume, strike)
                and 0 < lo <= op <= hi
                and lo <= cl <= hi
                and volume > 0
                and strike > 0
            )
            members[key] = dict(
                request=req,
                present=clock_masks(times),
                traded=clock_masks(traded),
                invalid_iv=stats["rows"] - stats["positive_iv"],
            )
    targets, summary = classify(spot, members)
    # Absence from both feeds cannot generate a targeted series repair.
    from volatility_lab.core.market_calendar import CalendarHorizonError, session_window
    observed = set(spot).union(*(row["present"] for row in members.values()))
    absent, unknown = [], []
    day = date.fromisoformat(start)
    while day < date.fromisoformat(stop):
        if (day - EPOCH).days not in observed:
            try:
                if session_window(day):
                    absent.append(day.isoformat())
            except CalendarHorizonError:
                unknown.append(day.isoformat())
        day += timedelta(days=1)
    summary.update(absent_sessions=absent, unverified_calendar_dates=unknown)
    targets.update({key: [str(EPOCH + timedelta(days=d)) for d in sorted(spot)] for key in damaged})
    entries = {}
    attempted = cached = outstanding = 0
    for key, days in sorted(targets.items()):
        todo = [day for day in days if day not in embedded.get(key, set())]
        attempted += len(days) - len(todo)
        if not todo:
            continue
        endpoint, req = requests[key]
        saved = [day for day in todo if cached_day(cache, endpoint, req, day)]
        cached += len(saved)
        outstanding += len(todo) - len(saved)
        entries[key] = {"days": todo}
        if saved:
            entries[key]["cached_days"] = saved
        if key in damaged:
            entries[key]["rebuild_member"] = True
    if before != file_sha(path):
        raise ValueError("Archive changed during audit: " + path.name)
    summary.update(
        source_rows=source_rows,
        option_rows=option_rows,
        shared_clock_provisional=bool(damaged),
        corrupt_members=damaged,
        already_attempted_days=attempted,
        cached_days=cached,
        estimated_requests=outstanding,
        sha256=before,
    )
    summary["structural_provider_gap"] = {"shared_spot_minutes": summary["shared_spot_minutes"]}
    summary["illiquid_or_invalid_iv"] = {
        "sparse_missing_minutes": summary["illiquid_missing_minutes"],
        "local_iv_review_rows": summary["invalid_iv_rows"],
    }
    summary["recoverable_targeted_gap"] = {
        "block_minutes": summary.get("recoverable_block_minutes", 0),
        "damaged_members": sorted(damaged),
        "unattempted_requests": outstanding,
    }
    return path.name, summary, entries


def archive_names():
    return [f"{s}_{a}_{b}.zip" for s in worker.SYMBOLS for a, b in worker.windows(worker.START, worker.END)]


def make_plan(folder, output, workers=1):
    paths = [folder / name for name in archive_names()]
    absent = [p.name for p in paths if not p.is_file()]
    if absent:
        raise ValueError("Missing planned ZIPs: " + ", ".join(absent))
    summaries, windows = {}, {}
    with ProcessPoolExecutor(max_workers=workers) as pool:
        for n, (name, summary, entries) in enumerate(pool.map(audit_window, paths), 1):
            summaries[name] = summary
            if entries:
                windows[name] = dict(sha256=summary["sha256"], series=entries)
            if n % 10 == 0:
                print(f"Verified {n}/{len(paths)} archives", flush=True)
    plan = dict(
        schema=SCHEMA,
        audited_windows=len(paths),
        estimated_requests=sum(x["estimated_requests"] for x in summaries.values()),
        windows=windows,
    )
    worker.write_atomic(output.with_name("offline-integrity-summary.json"), json.dumps(summaries, indent=2).encode())
    worker.write_atomic(output, json.dumps(plan, separators=(",", ":")).encode())
    return plan


def validate_plan(plan):
    if plan.get("schema") != SCHEMA or plan.get("audited_windows") != len(archive_names()):
        raise ValueError("Plan is not a complete offline audit")
    names = set(archive_names())
    count = 0
    for name, window in plan["windows"].items():
        if name not in names or not re.fullmatch("[0-9a-f]{64}", window["sha256"]):
            raise ValueError("Unrecognized archive or checksum")
        symbol, left, right = Path(name).stem.split("_")
        scope = {k for k, _, _ in worker.series(symbol, date.fromisoformat(left), date.fromisoformat(right), False)}
        if not window["series"]:
            raise ValueError("Empty target window")
        for key, entry in window["series"].items():
            days, cached = entry["days"], entry.get("cached_days", [])
            if (
                (key == "spot" and not entry.get("rebuild_member"))
                or key not in scope
                or not days
                or days != sorted(set(days))
                or cached != sorted(set(cached))
                or not set(cached) <= set(days)
                or any(not left <= d < right or date.fromisoformat(d).isoformat() != d for d in days)
            ):
                raise ValueError("Invalid or duplicated planned selector/day")
            count += len(days) - len(cached)
    if count != plan["estimated_requests"]:
        raise ValueError("Plan request count differs from its unique dated items")
    return count


def apply_window(path, targets, original_sha, plan_sha, session, *, dry_run=False):
    """Recheck the classification before calls. An old plan cannot widen the new audit."""
    _, summary, fresh = audit_window(path)
    if summary["sha256"] != original_sha:
        raise ValueError("Stale repair plan for " + path.name)
    remaining_requests = 0
    for key, entry in targets.items():
        allowed = fresh.get(key, {})
        if (
            not set(entry["days"]) <= set(allowed.get("days", []))
            or bool(entry.get("rebuild_member")) != bool(allowed.get("rebuild_member"))
            or not set(entry.get("cached_days", [])) <= set(allowed.get("cached_days", []))
        ):
            raise ValueError("Plan no longer matches verified gaps and receipts: " + key)
        if entry.get("rebuild_member") and entry["days"] != allowed["days"]:
            raise ValueError("Corrupt member requires all observed spot dates")
        remaining_requests += len(set(entry["days"]) - set(allowed.get("cached_days", [])))
    if dry_run:
        return remaining_requests
    symbol, left, right = path.stem.split("_")
    scope = list(worker.series(symbol, date.fromisoformat(left), date.fromisoformat(right), False))
    cache = path.with_name(path.stem + ".integrity.in-progress")
    if any(e.get("rebuild_member") for e in targets.values()):
        # publish_window backs up a damaged Drive revision before replacing it.
        marker = path.with_name(path.name + "." + original_sha + ".rejected")
        if not marker.exists():
            shutil.copyfile(path, marker)
    result, _ = worker.audit_archive(path, scope, session, cache, targets, plan_sha)
    return result


def restore_target_receipts(mirror, history, name, entries):
    folder = Path(name).stem + ".integrity.in-progress"
    parent = mirror._list_children(mirror.history_id).get(folder)
    if not parent:
        return
    existing = mirror._list_children(parent["id"])
    symbol, left, right = Path(name).stem.split("_")
    for key, _, req in worker.series(symbol, date.fromisoformat(left), date.fromisoformat(right), False):
        for day in entries.get(key, {}).get("days", []):
            wire = worker.daily_request(req, day)
            receipt = worker.digest(json.dumps(wire, sort_keys=True).encode()) + ".json"
            if receipt in existing:
                mirror._download_file(existing[receipt]["id"], history / folder / receipt)


def apply_hosted(plan, plan_sha, root, mirror, *, dry_run=False):
    history = root / mirror.history_name
    state_path = root / "options-integrity.json"
    state = worker.load_state(state_path)
    session = None
    pending_requests = 0
    try:
        for name, window in plan["windows"].items():
            remote_md5 = mirror.archive_files[name]["md5Checksum"]
            signed = state.get(name, {})
            if signed.get("targeted_repair_sha256") == plan_sha and signed.get("signature") == remote_md5:
                continue
            if worker.monotonic() >= worker.RUN_DEADLINE:
                raise worker.RunTimeBudgetReached()
            path = history / name
            mirror.restore_archive(name, path)
            with zipfile.ZipFile(path) as archive:
                manifest = json.loads(archive.read("manifest.json"))
            if manifest.get("targeted_repair_sha256") == plan_sha:
                # An earlier upload committed before the writer saved the status.
                _, verified, _ = audit_window(path)
                if verified["corrupt_members"]:
                    raise ValueError("Previously applied archive failed verification: " + name)
                stats = manifest["coverage"]
            else:
                entries = window["series"]
                restore_target_receipts(mirror, history, name, entries)
                if dry_run:
                    pending_requests += apply_window(path, entries, window["sha256"], plan_sha, None, dry_run=True)
                    path.unlink()
                    continue
                if session is None and any(set(e["days"]) - set(e.get("cached_days", [])) for e in entries.values()):
                    session = worker.open_dhan_session_from_env()
                    claims_part = session.headers["access-token"].split(".")[1]
                    claims = json.loads(base64.urlsafe_b64decode(claims_part + "=" * (-len(claims_part) % 4)))
                    account = os.environ.get("DHAN_CLIENT_ID") or claims.get("dhanClientId") or claims.get("clientId")
                    if account:
                        session.headers["client-id"] = str(account)
                stats = apply_window(path, entries, window["sha256"], plan_sha, session)
                symbol, left, right = path.stem.split("_")
                coverage_path = history / (symbol + "_coverage.csv")
                coverage = worker.read_coverage(coverage_path)
                worker.update_coverage(coverage, symbol, left, right, stats)
                worker.write_coverage(coverage_path, coverage)
                mirror.publish_window(
                    history,
                    name,
                    coverage_path,
                    path.stem + ".integrity.in-progress",
                    replace=True,
                    retain_partial=True,
                )
            if dry_run:
                continue
            remaining = {
                k: dict(missing_minutes=v["missing_spot_minutes"], invalid_iv=v["rows"] - v["positive_iv"])
                for k, v in stats.items()
                if k != "spot" and (v["missing_spot_minutes"] or v["rows"] != v["positive_iv"])
            }
            state[name] = dict(
                targeted_repair_sha256=plan_sha,
                signature=mirror.archive_files[name]["md5Checksum"],
                retry=False,
                remaining=remaining,
                request_errors={},
            )
            worker.save_json(state_path, state)
    finally:
        if session is not None:
            session.close()
    if dry_run:
        print(f"Current plan requires {pending_requests} uncached daily Dhan requests before retries.", flush=True)


def run(args):
    if args.offline_audit:
        plan = make_plan(args.offline_audit, args.output, args.workers)
        print(
            f"{plan['audited_windows']} verified ZIPs; {validate_plan(plan)} planned Dhan data requests. {args.output}"
        )
        return
    if args.repair_plan:
        plan, plan_sha = read_plan(args.repair_plan)
        if args.dry_run or not plan["windows"]:
            return
    else:
        plan = plan_sha = None
    with TemporaryDirectory(prefix="dhan-targeted-") as tmp:
        run_drive_plan(args, Path(tmp), plan, plan_sha)


def read_plan(path, expected=None):
    raw = path.read_bytes()
    plan_sha = worker.digest(raw)
    if expected is not None and plan_sha != expected:
        raise ValueError("Drive repair plan checksum differs")
    plan = json.loads(raw)
    print(f"{validate_plan(plan)} planned daily Dhan requests at audit time (excluding network retries).", flush=True)
    return plan, plan_sha


def run_drive_plan(args, root, plan, plan_sha):
    staging_id = os.environ.get("DHAN_STAGING_FOLDER_ID", "1sauTXWOxaVR-Rxssv5cwGzYcnwJOsJiy")
    creds = worker.drive_credentials()
    mirror = worker.DriveMirror(staging_id, root, creds)
    if args.drive_plan_sha256:
        if not re.fullmatch("[0-9a-f]{64}", args.drive_plan_sha256):
            raise ValueError("Expected a SHA-256 for the private repair plan")
        entry = mirror._list_children(staging_id)["targeted-repair-plan.json"]
        plan_path = root / "targeted-repair-plan.json"
        mirror._download_file(entry["id"], plan_path)
        plan, plan_sha = read_plan(plan_path, args.drive_plan_sha256)
        if not plan["windows"]:
            return
    docs, doc_id = worker.lock_document(creds, staging_id)
    runner = (
        "github-" + os.environ["GITHUB_RUN_ID"] + "-attempt-" + os.environ["GITHUB_RUN_ATTEMPT"]
        if os.environ.get("GITHUB_ACTIONS") == "true"
        else "local"
    )
    with worker.exclusive_writer(docs, doc_id, runner) as acquired:
        if not acquired:
            raise RuntimeError("Another writer holds the Dhan checkpoint")
        worker.DRIVE_MIRROR = mirror
        mirror.pull_startup_state()
        if worker.legacy_busy(root):
            raise RuntimeError("Legacy writer still owns the archive")
        minutes = float(os.environ.get("MAX_RUN_MINUTES", "320"))
        if not 1 <= minutes <= 320:
            raise ValueError("MAX_RUN_MINUTES must be between 1 and 320")
        worker.RUN_DEADLINE = worker.monotonic() + 60 * minutes
        if not args.dry_run:
            worker.request_pacer = worker.DownloadPacer(root / "options-request-budget.json")
        try:
            apply_hosted(plan, plan_sha, root, mirror, dry_run=args.dry_run)
        except worker.RunTimeBudgetReached:
            raise SystemExit("Runtime limit reached. Resume the same plan from the verified receipts.") from None
