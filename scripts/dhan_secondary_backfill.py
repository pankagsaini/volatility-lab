"""Archive the five-year secondary-index Dhan seed in the primary historical Drive."""
from datetime import date, datetime, timedelta, timezone
import json
import os
import zipfile
from pathlib import Path
from shutil import rmtree
from tempfile import TemporaryDirectory
from time import monotonic

import dhan_options_downloader as dhan
import dhan_sensex_repair as sensex_repair

START, END = date(2021, 12, 5), date(2026, 12, 5)  # End is exclusive.
HISTORY = "secondary-five-year_2021-12-05_2026-12-04"
OWNER = "pankajsaini2148@gmail.com"
# Keep the original NSE/FAOP/64506 window boundaries for existing archives and spot chunks.
INDICES = {
    "SENSEX": (51, "BSE_FNO", None),
    "MIDCPNIFTY": (442, "NSE_FNO", date(2024, 11, 18)),
    "FINNIFTY": (27, "NSE_FNO", date(2024, 11, 19)),
}


# NSE/FAOP/50968 introduced MIDCPNIFTY options on 24 January 2022.
MIDCAP_OPTION_LAUNCH = date(2022, 1, 24)
SENSEX_OPTION_RELAUNCH = date(2023, 5, 15)
EMPTY_SENSEX_RECEIPT = {"state": "before_relaunch", "first_relaunch": str(SENSEX_OPTION_RELAUNCH),
                        "source": "BSE 20230327-65 / 20230427-25", "probed_rows": 0}


def before_options_listing(symbol, stop):
    return symbol == "MIDCPNIFTY" and stop <= MIDCAP_OPTION_LAUNCH


def plan():
    # First prove current broker access for each index, then prioritize the oldest
    # history while it remains within the broker's rolling retention period.
    last = END - timedelta(days=1)
    for start, stop in [(last, END), *dhan.windows(START, last)]:
        for symbol, (_, _, weekly_last) in INDICES.items():
            boundary = weekly_last + timedelta(days=1) if weekly_last else stop
            if start < boundary < stop:
                yield symbol, start, boundary
                yield symbol, boundary, stop
            else:
                yield symbol, start, stop


def selectors(symbol, start, stop):
    sid, exchange, _ = INDICES[symbol]
    cycles = ("MONTH", "WEEK") if symbol == "SENSEX" else ("MONTH",)
    return dhan.index_series(sid, exchange, cycles, start, stop)


def before_relaunch(symbol, stop):
    return symbol == "SENSEX" and stop <= SENSEX_OPTION_RELAUNCH


def window_verified(mirror, report, symbol, start, stop):
    name = f"{symbol}_{start}_{stop}.zip"
    receipt = report.get(name, {})
    remote = mirror.archive_files.get(name)
    if remote:
        return bool(receipt.get("md5") and receipt["md5"] == remote.get("md5Checksum"))
    return before_relaunch(symbol, stop) and receipt == EMPTY_SENSEX_RECEIPT


def checkpoint(path, item):
    path.parent.mkdir(parents=True, exist_ok=True)
    dhan.save_json(path, item)
    if dhan.DRIVE_MIRROR is not None:
        dhan.DRIVE_MIRROR.checkpoint_receipt(path)
        dhan.DRIVE_MIRROR.flush_checkpoints()


def probe_sessions(partial, start, stop, selector):
    """Read the independently archived SENSEX spot window, checking its selector and digest."""
    _, endpoint, request = selector
    path = partial / "spot.json"
    if path.is_file():
        raw = path.read_bytes()
    else:
        chunk = dhan.index_chunk(partial.parent.parent, "SENSEX", start, stop)
        if not chunk.is_file():
            mirror = dhan.DRIVE_MIRROR
            if mirror is None:
                raise ValueError("Missing archived SENSEX spot window")
            parent = mirror.history_id
            for name in ("index-candles-1m", "SENSEX", chunk.name):
                parent = mirror._list_children(parent)[name]["id"]
            chunk.parent.mkdir(parents=True, exist_ok=True)
            mirror._download_file(parent, chunk)
        with zipfile.ZipFile(chunk) as archive:
            raw = archive.read("spot.json")
            if dhan.digest(raw) != json.loads(archive.read("manifest.json"))["raw_sha256"]:
                raise ValueError("SENSEX spot receipt digest differs")
    spot = json.loads(raw)
    if spot["endpoint"] != endpoint or not dhan.same_request(spot["request"], request):
        raise ValueError("SENSEX spot selector differs")
    days = set(dhan.measure(spot["response"], endpoint, request)["dates"])
    if not days:
        raise ValueError("No spot sessions to validate split SENSEX probes")
    return days


def cached_probe(item, endpoint, request, days):
    if item["endpoint"] != endpoint or not dhan.same_request(item["request"], request):
        raise ValueError("Stored probe selector differs")
    if dhan.measure(item["response"], endpoint, request)["rows"]:
        return True
    if "source_responses" in item:
        covered = set()
        for entry in item["source_responses"]:
            sub = entry["request"]
            left, right = sub["fromDate"], sub["toDate"]
            if (not request["fromDate"] <= left < right <= request["toDate"] or
                    not dhan.same_request(sub, dict(request, fromDate=left, toDate=right))):
                raise ValueError("Stored split probe scope differs")
            if dhan.measure(entry["response"], endpoint, sub)["rows"]:
                raise ValueError("Empty summary disagrees with its split probe")
            covered.update(d for d in days if left <= d < right)
        if covered != days:
            raise ValueError("Stored split probes miss spot sessions")
    return False


def probe_sensex(session, start, stop, partial):
    """Validate four ATM selectors. Retry range failures only on archived spot sessions."""
    sid, exchange, _ = INDICES["SENSEX"]
    grid = dhan.index_series(sid, exchange, ("MONTH", "WEEK"), start, stop, pilot=True)
    spot = next(grid)
    days = None
    for key, endpoint, request in grid:
        member = partial / (key + ".json")
        folder = partial / (key + ".days")
        path = folder / "_full_partial.json"
        if member.is_file():
            try:
                item = json.loads(member.read_bytes())
                if "source_responses" in item and days is None:
                    days = probe_sessions(partial, start, stop, spot)
                if cached_probe(item, endpoint, request, days):
                    return True
                continue
            except dhan.DATA_ERRORS:
                dhan.quarantine(member)
        if path.is_file():
            try:
                entry = json.loads(path.read_bytes())
                if not dhan.same_request(entry["request"], request):
                    raise ValueError("Stored probe selector differs")
                if dhan.measure(entry["response"], endpoint, request)["rows"]:
                    return True
                continue
            except dhan.DATA_ERRORS:
                dhan.quarantine(path)
        response = None
        try:
            response = dhan.call_api(session, endpoint, request)
            rows = dhan.measure(response, endpoint, request)["rows"]
        except (dhan.DhanHTTPError, *dhan.DATA_ERRORS) as exc:
            if isinstance(exc, dhan.DhanHTTPError) and not dhan.selector_error(exc):
                raise
            checkpoint(folder / "probe-range.rejected", dict(request=request, response=response, error=str(exc),
                                                        retrieved_utc=datetime.now(timezone.utc).isoformat()))
            print("Splitting rejected SENSEX probe", start, key, str(exc), flush=True)
            try:
                if days is None:
                    days = probe_sessions(partial, start, stop, spot)
                folder.mkdir(parents=True, exist_ok=True)
                fetched = dhan.get_option_window(session, request, days, folder, repair=True)
                item = dict(schema=dhan.VERSION, provider="Dhan", endpoint=endpoint, request=request,
                            retrieved_utc=datetime.now(timezone.utc).isoformat(), **fetched)
                rows = cached_probe(item, endpoint, request, days)
            except dhan.DhanHTTPError as failure:
                if not dhan.selector_error(failure):
                    raise
                raise dhan.IncompleteOptionWindow({key: str(failure)}) from failure
            except dhan.UnresolvedOptionRequests as failure:
                raise dhan.IncompleteOptionWindow({key: failure.requests_failed}) from failure
            except dhan.DATA_ERRORS as failure:
                raise dhan.IncompleteOptionWindow({key: str(failure)}) from failure
            checkpoint(member, item)
        else:
            checkpoint(path, dict(request=request, response=response, retrieved_utc=datetime.now(timezone.utc).isoformat()))
        if rows:
            return True
    return False


def legacy_coverage(path, symbol, start, stop):
    # Recover a published ZIP if the previous runner stopped before saving its MD5 receipt.
    sid, exchange, last_weekly = INDICES[symbol]
    if last_weekly and start <= last_weekly:
        scope = list(dhan.index_series(sid, exchange, ("MONTH", "WEEK"), start, stop))
        try:
            return dhan.verified_bundle(path, scope)
        except dhan.DATA_ERRORS:
            pass  # Normal collection checks the monthly plan and retains any damaged archive.


def verify_destination(credentials, folder_id):
    from googleapiclient.discovery import build

    drive = build("drive", "v3", credentials=credentials, cache_discovery=False)
    account = drive.about().get(fields="user(emailAddress),storageQuota(limit)").execute(num_retries=3)
    folder = drive.files().get(fileId=folder_id, fields="owners(emailAddress),mimeType,trashed").execute(num_retries=3)
    if (account["user"]["emailAddress"].lower() != OWNER or folder.get("trashed")
            or folder["mimeType"] != dhan.DriveMirror.FOLDER_MIME
            or OWNER not in {owner["emailAddress"].lower() for owner in folder["owners"]}):
        raise RuntimeError("The destination must be Pankaj1's historical Drive folder.")
    print("Verified Pankaj1 historical Drive. Storage quota in bytes:", account.get("storageQuota", {}).get("limit"), flush=True)


def queue_rolling_sync():
    token = os.getenv("GITHUB_TOKEN")
    if not token or os.getenv("QUEUE_ROLLING_SYNC") != "true" or os.getenv("GITHUB_REF") != "refs/heads/master":
        return
    import requests

    url = f"https://api.github.com/repos/{os.environ['GITHUB_REPOSITORY']}/actions/workflows/rolling-drive.yml/dispatches"
    try:
        response = requests.post(url, headers={"Authorization": f"Bearer {token}"},
                                 json={"ref": "master"}, timeout=10)
        response.raise_for_status()
    except requests.RequestException:
        print("Immediate Backtest sync unavailable. The hourly reconciliation will retry.", flush=True)


def archive(root, mirror, report, save, session):
    folder = root / HISTORY
    coverage_path = folder / "coverage.csv"
    coverage = dhan.read_coverage(coverage_path)
    # Retry unresolved ranges after giving every untried range a turn.
    windows = sorted(plan(), key=lambda w: report.get(f"{w[0]}_{w[1]}_{w[2]}.zip", {}).get("attempts", 0))
    for symbol, start, stop in windows:
        stem = f"{symbol}_{start}_{stop}"
        name = stem + ".zip"
        receipt = report.get(name, {})
        if before_options_listing(symbol, stop):
            if receipt.get("state") != "before_listing" and not receipt.get("md5"):
                report[name] = {"state": "before_listing", "first_listing": str(MIDCAP_OPTION_LAUNCH),
                                "source": "NSE/FAOP/50968"}
                save()
            continue
        remote = mirror.archive_files.get(name)
        if window_verified(mirror, report, symbol, start, stop):
            continue
        if dhan.RUN_DEADLINE is not None and monotonic() >= dhan.RUN_DEADLINE:
            raise dhan.RunTimeBudgetReached()
        if remote:
            mirror.restore_archive(name, folder / name)
        else:
            mirror.pull_in_progress(folder, stem + ".in-progress")
        print("Requesting", stem, flush=True)
        try:
            if not remote and before_relaunch(symbol, stop):
                if not probe_sensex(session, start, stop, folder / (stem + ".in-progress")):
                    report[name] = EMPTY_SENSEX_RECEIPT.copy()
                    save()
                    print("Four validated empty SENSEX ATM probes", stem, flush=True)
                    continue
            if not remote and (symbol, start, stop) == sensex_repair.WINDOW:
                sensex_repair.stage_joint_expiry(folder / (stem + ".in-progress"), selectors(symbol, start, stop))
            stats = legacy_coverage(folder / name, symbol, start, stop) if remote else None
            if stats is None:
                stats = dhan.collect_bundle(folder, symbol, start, stop, False, session,
                                            selectors=selectors(symbol, start, stop), allow_empty_spot=True)
        except dhan.IncompleteOptionWindow as exc:
            report[name] = {"attempts": receipt.get("attempts", 0) + 1, "unresolved": sorted(exc.gaps),
                            "failure_details": exc.gaps}
            mirror.push_in_progress_all()
            # A runner can visit many unavailable windows. Retain them in Drive,
            # then release just this window's temporary local files.
            partial = folder / (stem + ".in-progress")
            if partial.exists():
                rmtree(partial)
            (folder / (name + ".part")).unlink(missing_ok=True)
            save()
            print("Unresolved", stem, sorted(exc.gaps), flush=True)
            continue
        dhan.update_coverage(coverage, symbol, start, stop, stats)
        dhan.write_coverage(coverage_path, coverage)
        mirror.publish_window(folder, name, coverage_path, stem + ".in-progress")
        item = mirror.archive_files[name]
        report[name] = {
            "md5": item["md5Checksum"], "bytes": int(item["size"]), "spot_rows": stats["spot"]["rows"],
            "option_rows": sum(values["rows"] for key, values in stats.items() if key != "spot"),
            "spot_first_epoch": stats["spot"]["first"], "spot_last_epoch": stats["spot"]["last"],
        }
        save()
        queue_rolling_sync()
        print("Verified on Drive", stem, report[name], flush=True)
    return all(window_verified(mirror, report, symbol, start, stop) for symbol, start, stop in windows
               if not before_options_listing(symbol, stop))


def archive_spot(root, mirror, session):
    """Publish an independently usable minute CSV for each underlying before the option grid."""
    parent = mirror._ensure_folder(mirror.history_id, "index-candles-1m")
    existing = mirror._list_children(parent)
    status = root / "spot-coverage.json"
    if status.name in existing:
        mirror._download_file(existing[status.name]["id"], status)
    report = json.loads(status.read_bytes()) if status.is_file() else {}

    for symbol in INDICES:
        periods = sorted((left, right) for sym, left, right in plan() if sym == symbol)
        saved = report.get(symbol, {})
        remote = existing.get(saved.get("file"), {})
        if saved.get("complete") and saved.get("md5") and saved["md5"] == remote.get("md5Checksum"):
            continue
        chunk_folder = mirror._ensure_folder(parent, symbol)
        chunks = mirror._list_children(chunk_folder)
        verified, missing, rows, first, last = [], [], 0, None, None
        for left, right in periods:
            path = dhan.index_chunk(root, symbol, left, right)
            path.parent.mkdir(parents=True, exist_ok=True)
            if path.name in chunks:
                mirror._download_file(chunks[path.name]["id"], path)
            try:
                counts = dhan.collect_index_window(root, session, symbol, left, right,
                                                   spot_selector=next(selectors(symbol, left, right)), allow_empty=True)
            except dhan.DhanHTTPError as error:
                if not dhan.selector_error(error):
                    raise
                missing.append({"start": str(left), "end_exclusive": str(right), "broker_code": error.code})
                continue
            chunks[path.name] = mirror._upload_file(chunk_folder, path, "application/zip", children=chunks)
            verified.append((left, right))
            rows += counts["rows"]
            if counts["rows"]:
                first = counts["first"] if first is None else min(first, counts["first"])
                last = counts["last"] if last is None else max(last, counts["last"])
        entry = dict(complete=len(verified) == len(periods), requested=len(periods), verified=len(verified),
                     rows=rows, first_epoch=first, last_epoch=last, unresolved=missing)
        if rows:
            name = dhan.assemble_index(root, symbol, verified, rows)
            path = root / "index-candles-1m" / name
            if missing:
                path = path.rename(path.with_name(symbol + "_available_1minute.csv.zip"))
            remote = mirror._upload_file(parent, path, "application/zip", children=existing)
            entry.update(file=path.name, md5=remote["md5Checksum"])
        report[symbol] = entry
        dhan.save_json(status, report)
        mirror._upload_file(parent, status, "application/json")
        print("Verified underlying", symbol, entry, flush=True)
    return all(report.get(s, {}).get("complete") for s in INDICES)


def run(root, staging_id, credentials):
    mirror = dhan.DriveMirror(staging_id, root, credentials, history_name=HISTORY)
    dhan.DRIVE_MIRROR = mirror
    mirror.pull_startup_state()
    progress = root / HISTORY / "progress.json"
    existing = mirror._list_children(mirror.history_id)
    if progress.name in existing:
        mirror._download_file(existing[progress.name]["id"], progress)
    report = json.loads(progress.read_bytes()) if progress.is_file() else {}
    planned = [window for window in plan() if not before_options_listing(window[0], window[2])]

    def save():
        dhan.save_json(progress, report)
        mirror.upload_summary(progress)

    completion = root / HISTORY / "completed.json"
    if completion.name in existing and all(window_verified(mirror, report, *window) for window in planned):
        print("All", len(planned), "verified window receipts already match Drive.")
        return
    minutes = int(os.getenv("MAX_RUN_MINUTES", "58"))
    if not 1 <= minutes <= 320:
        raise ValueError("Run minutes must be between 1 and 320.")
    dhan.RUN_DEADLINE = monotonic() + minutes * 60
    dhan.request_pacer = dhan.DownloadPacer(root / "options-request-budget.json")
    with dhan.open_dhan_session_from_env() as session:
        try:
            profile = dhan.call_api_with_retries(session, "profile")
            if str(profile.get("dataPlan", "")).lower() != "active":
                raise RuntimeError("Dhan did not confirm an active Data API entitlement.")
            session.headers["client-id"] = str(profile.get("dhanClientId") or profile["clientId"])
            spot_complete = archive_spot(root, mirror, session)
            complete = archive(root, mirror, report, save, session) and spot_complete
        except dhan.RunTimeBudgetReached:
            mirror.push_in_progress_all()
            save()
            if output := os.getenv("GITHUB_OUTPUT"):
                with open(output, "a", encoding="utf-8") as handle:
                    handle.write("checkpointed=true\n")
            print("Time budget reached. Verified checkpoints will resume on the next run.")
            return
    if not complete:
        raise RuntimeError("Some broker requests remain unresolved. See the private progress and coverage reports.")
    skipped = sum(report[f"{sym}_{start}_{stop}.zip"] == EMPTY_SENSEX_RECEIPT for sym, start, stop in planned)
    dhan.save_json(completion, {"verified_options_windows": len(planned) - skipped,
                                "before_relaunch_windows": skipped, "indices": sorted(INDICES)})
    mirror.upload_summary(completion)


if __name__ == "__main__":
    staging_id = os.environ["DHAN_STAGING_FOLDER_ID"]
    creds = dhan.drive_credentials()
    verify_destination(creds, staging_id)
    docs, doc_id = dhan.lock_document(creds, staging_id)
    runner = f"github-{os.environ['GITHUB_RUN_ID']}-attempt-{os.environ['GITHUB_RUN_ATTEMPT']}"
    with dhan.exclusive_writer(docs, doc_id, runner) as acquired:
        if acquired:
            with TemporaryDirectory() as tmp:
                run(Path(tmp), staging_id, creds)
        else:
            print("Another Dhan writer has the lock. The scheduled run will retry.")
