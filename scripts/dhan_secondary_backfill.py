"""Archive the five-year secondary-index Dhan seed in the primary historical Drive."""
from datetime import date, timedelta
import json
import os
from pathlib import Path
from shutil import rmtree
from tempfile import TemporaryDirectory
from time import monotonic

import dhan_options_downloader as dhan

START, END = date(2021, 12, 5), date(2026, 12, 5)  # End is exclusive.
HISTORY = "secondary-five-year_2021-12-05_2026-12-04"
OWNER = "pankajsaini2148@gmail.com"
# Last weekly trading dates from NSE/FAOP/64506.
INDICES = {
    "SENSEX": (51, "BSE_FNO", None),
    "MIDCPNIFTY": (442, "NSE_FNO", date(2024, 11, 18)),
    "FINNIFTY": (27, "NSE_FNO", date(2024, 11, 19)),
}


def plan():
    # First prove current broker access for each index, then prioritize the oldest
    # history while it remains within the broker's rolling retention period.
    last = END - timedelta(days=1)
    for start, stop in [(last, END), *dhan.windows(START, last)]:
        for symbol, (_, _, weekly_last) in INDICES.items():
            # Separate the weekly expiry change so every selector covers its entire bundle.
            boundary = weekly_last + timedelta(days=1) if weekly_last else stop
            if start < boundary < stop:
                yield symbol, start, boundary
                yield symbol, boundary, stop
            else:
                yield symbol, start, stop


def selectors(symbol, start, stop):
    sid, exchange, weekly_last = INDICES[symbol]
    cycles = ("MONTH", "WEEK") if weekly_last is None or start <= weekly_last else ("MONTH",)
    return dhan.index_series(sid, exchange, cycles, start, stop)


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
        remote = mirror.archive_files.get(name)
        if remote and receipt.get("md5") == remote.get("md5Checksum") and receipt.get("md5"):
            continue
        if dhan.RUN_DEADLINE is not None and monotonic() >= dhan.RUN_DEADLINE:
            raise dhan.RunTimeBudgetReached()
        if remote:
            mirror.restore_archive(name, folder / name)
        else:
            mirror.pull_in_progress(folder, stem + ".in-progress")
        print("Requesting", stem, flush=True)
        try:
            stats = dhan.collect_bundle(folder, symbol, start, stop, False, session,
                                        selectors=selectors(symbol, start, stop), allow_empty_spot=True)
        except dhan.IncompleteOptionWindow as exc:
            report[name] = {"attempts": receipt.get("attempts", 0) + 1, "unresolved": sorted(exc.gaps)}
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
        print("Verified on Drive", stem, report[name], flush=True)
    return all("md5" in report.get(f"{symbol}_{start}_{stop}.zip", {}) for symbol, start, stop in windows)


def run(root, staging_id, credentials):
    mirror = dhan.DriveMirror(staging_id, root, credentials, history_name=HISTORY)
    dhan.DRIVE_MIRROR = mirror
    mirror.pull_startup_state()
    progress = root / HISTORY / "progress.json"
    existing = mirror._list_children(mirror.history_id)
    if progress.name in existing:
        mirror._download_file(existing[progress.name]["id"], progress)
    report = json.loads(progress.read_bytes()) if progress.is_file() else {}
    planned = list(plan())

    def save():
        dhan.save_json(progress, report)
        mirror.upload_summary(progress)

    def verified(symbol, start, stop):
        name = f"{symbol}_{start}_{stop}.zip"
        signature = report.get(name, {}).get("md5")
        return signature and signature == mirror.archive_files.get(name, {}).get("md5Checksum")

    if all(verified(*window) for window in planned):
        print("All", len(planned), "verified window receipts already match Drive.")
        return
    minutes = int(os.getenv("MAX_RUN_MINUTES", "215"))
    if not 1 <= minutes <= 320:
        raise ValueError("Run minutes must be between 1 and 320.")
    dhan.RUN_DEADLINE = monotonic() + minutes * 60
    dhan.request_pacer = dhan.DownloadPacer(root / "options-request-budget.json")
    with dhan.open_dhan_session_from_env() as session:
        profile = dhan.call_api_with_retries(session, "profile")
        if str(profile.get("dataPlan", "")).lower() != "active":
            raise RuntimeError("Dhan did not confirm an active Data API entitlement.")
        session.headers["client-id"] = str(profile.get("dhanClientId") or profile["clientId"])
        try:
            complete = archive(root, mirror, report, save, session)
        except dhan.RunTimeBudgetReached:
            mirror.push_in_progress_all()
            save()
            print("Time budget reached. Verified checkpoints will resume on the next run.")
            return
    if not complete:
        raise RuntimeError("Some broker requests remain unresolved. See the private progress and coverage reports.")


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
