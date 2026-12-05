"""Maintain the private combined database from new broker captures using Drive only."""

import argparse
from collections import defaultdict
import hashlib
import json
import os
from pathlib import Path
import sys
import re
import tempfile

import duckdb

# The standalone Dhan downloader also serves the hosted backfill workflow.
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from broker_history_year import extract, publish_years, year_plan, year_report
from broker_history_database import init, load, resolve_expiries
from broker_history_legacy import build_legacy
from broker_history_store import (
    build_candles,
    build_dhan,
    revision,
    build_extra,
    build_quotes,
    quote_revision,
    window_order,
)
from dhan_options_downloader import DriveMirror, drive_credentials

SYNC_REVISION = "broker-history-strike-v2"
BOOK = "combined_history.duckdb"
FOLDER = "Volatility Lab - combined broker history"


def md5(path):
    with path.open("rb") as f:
        return hashlib.file_digest(f, "md5").hexdigest()


def digest_pair(path):
    a, b = hashlib.md5(), hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            a.update(block)
            b.update(block)
    return a.hexdigest(), b.hexdigest()


def manifest(db):
    db.execute(
        "CREATE TABLE IF NOT EXISTS drive_inputs(kind VARCHAR,name VARCHAR,signature VARCHAR,PRIMARY KEY(kind,name))"
    )
    # A previous database can predate additional fields extracted from unchanged source bytes.
    for kind, companions in (
        ("quotes", ("forwards", "session_calendar", "chain_oi")),
        ("rolling", ("dhan_coverage", "dhan_spot")),
    ):
        for companion in companions:
            db.execute(
                """DELETE FROM drive_inputs d WHERE d.kind=? AND NOT EXISTS
               (SELECT 1 FROM imported_shards main JOIN imported_shards extra
                ON main.shard=extra.shard AND main.input_sha=extra.input_sha
                WHERE main.kind=d.kind AND main.shard=d.name||'.parquet' AND extra.kind=?)""",
                [kind, companion],
            )
    return {(k, n): s for k, n, s in db.execute("SELECT * FROM drive_inputs").fetchall()}


def stamp_local(dbpath, dhan, upstox):
    """Bind local input revisions to Drive's binary MD5, only for already imported exact bytes."""
    with duckdb.connect(str(dbpath)) as db:
        old = manifest(db)
        shards = {(k, n): s for k, n, s in db.execute("SELECT kind,shard,input_sha FROM imported_shards").fetchall()}

        def stamp(kind, name, files):
            if (kind, name) in old or (kind, name + ".parquet") not in shards:
                return
            sums = [(f.name, *digest_pair(f)) for f in sorted(files)]
            local = quote_revision([(n, s) for n, m, s in sums]) if kind == "quotes" else sums[0][2]
            remote = quote_revision([(n, m) for n, m, s in sums]) if kind == "quotes" else sums[0][1]
            if kind == "quotes" and any(
                shards.get((scope, name + ".parquet")) != local
                for scope in ("forwards", "session_calendar", "chain_oi")
            ):
                return
            if kind == "rolling" and any(
                shards.get((scope, name + ".parquet")) != local for scope in ("dhan_coverage", "dhan_spot")
            ):
                return
            if local == shards[kind, name + ".parquet"]:
                db.execute("INSERT INTO drive_inputs VALUES (?,?,?)", [kind, name, remote])

        for f in sorted(dhan.glob("*_????-??-??_????-??-??.zip")):
            stamp("rolling", f.stem, [f])
        days = defaultdict(list)
        for f in upstox.glob("????-??-??_snapshot_*.json.gz"):
            days[f.name[:10]].append(f)
        for day, files in days.items():
            stamp("quotes", day, files)
        for f in (upstox / "historical_candles").glob("*/*"):
            if f.name.endswith((".zip", ".json.gz")):
                stamp("candles", f.parent.name + "_" + f.name, [f])
        for f in upstox.glob("????-??-??_1minute_consolidated_*.json.gz"):
            stamp("candles", f.name, [f])
        db.execute("CHECKPOINT")


def raw_children(drive, folder):
    """Read-only inventory. Drive permits duplicate names in the live collector folder."""
    token = None
    while True:
        page = (
            drive.service.files()
            .list(
                q=f"'{folder}' in parents and trashed = false",
                fields="nextPageToken,files(id,name,mimeType,size,md5Checksum)",
                pageSize=1000,
                pageToken=token,
            )
            .execute(num_retries=3)
        )
        yield from page.get("files", [])
        token = page.get("nextPageToken")
        if not token:
            return


def raw_versions(files):
    by_name = defaultdict(dict)
    for item in sorted(files, key=lambda f: f["id"]):
        md5sum = item.get("md5Checksum")
        if not re.fullmatch(r"[0-9a-f]{32}", md5sum or ""):
            raise ValueError("Missing archive checksum: " + item["name"])
        by_name[item["name"]].setdefault((md5sum, int(item["size"])), item)
    for name, versions in sorted(by_name.items()):
        for index, ((digest, _), item) in enumerate(sorted(versions.items())):
            if index:
                suffix = ".json.gz" if name.endswith(".json.gz") else ".zip"
                item = {**item, "name": name.removesuffix(suffix) + "__" + digest + suffix}
            yield item


def remote_inputs(drive, live_id):
    result = {}
    for name, item in drive.archive_files.items():
        if re.fullmatch(r"(NIFTY|BANKNIFTY)_\d{4}-\d\d-\d\d_\d{4}-\d\d-\d\d\.zip", name):
            result["rolling", name[:-4]] = [item]
    roots = list(raw_children(drive, live_id))
    captures = [
        f
        for f in roots
        if re.fullmatch(r"\d{4}-\d\d-\d\d_(?:snapshot|1minute_consolidated)_[\w.-]+\.json\.gz", f["name"])
    ]
    for item in raw_versions(captures):
        name = item["name"]
        if "_snapshot_" in name:
            result.setdefault(("quotes", name[:10]), []).append(item)
        else:
            result["candles", name] = [item]
    groups = defaultdict(list)
    for parent in roots:
        if parent["name"] != "historical_candles" or parent["mimeType"] != drive.FOLDER_MIME:
            continue
        for day in raw_children(drive, parent["id"]):
            if not re.fullmatch(r"\d{4}-\d\d-\d\d", day["name"]) or day["mimeType"] != drive.FOLDER_MIME:
                continue
            groups[day["name"]].extend(
                f for f in raw_children(drive, day["id"]) if re.fullmatch(r"[\w.-]+(?:\.json\.gz|\.zip)", f["name"])
            )
    for day, files in groups.items():
        for item in raw_versions(files):
            result["candles", day + "_" + item["name"]] = [item]
    return result


def signature(kind, files):
    if kind == "quotes":
        return quote_revision(sorted((f["name"], f["md5Checksum"]) for f in files))
    return files[0]["md5Checksum"]


def fetch(drive, item, destination):
    drive._download_file(item["id"], destination)
    if destination.stat().st_size != int(item["size"]) or md5(destination) != item["md5Checksum"]:
        raise ValueError("Drive file changed in transit: " + destination.name)


# Session bounds measured on the original private archive revisions. Changed files are scanned in full.
FROZEN_CANDLES = ("00b6622d3d6f68d9d85a4519845f90b3", "1e0ee9a14f3be5209a0ee69e7e51867e")
FROZEN_LEGACY = "24ff334752f5a464b68b07d5e99b32c5"


def bootstrap_years(drive, folder, live_id, work):
    archives_parent = (
        drive.service.files().get(fileId=drive.staging_id, fields="parents").execute(num_retries=3)["parents"]
    )
    archives = drive._list_children(archives_parent[0])
    candle_file = archives["backtest_1minute_5year_archive.zip"]
    queue = archives["queue.sqlite"]
    legacy = archives["quote_archive_complete.zip"]
    current = drive._list_children(folder)
    dated = remote_inputs(drive, live_id)
    status_name = "annual_history_status.json"
    status_path = work / status_name
    released = {}
    if status_name in current:
        fetch(drive, current[status_name], status_path)
        released = json.loads(status_path.read_bytes()).get("releases", {})
    status = {"releases": released}
    for year in range(2021, 2027):
        start, stop, required = year_plan(year)
        sources = [n.removesuffix(".parquet") + ".zip" for n in required]
        missing = [n for n in sources if n not in drive.archive_files]
        if missing:
            status.update(
                next_year=year,
                current_windows=len(sources) - len(missing),
                required_windows=len(sources),
                missing=missing,
            )
            print(
                f"{year}: {len(sources) - len(missing)}/{len(sources)} overlapping archives. Waiting for {missing[0]}."
            )
            if len(missing) == len(sources):
                break
            sources = [n for n in sources if n not in missing]
        parts = [
            (k, n, files)
            for (k, n), files in sorted(dated.items())
            if k != "rolling" and str(start) <= n[:10] < str(stop)
        ]
        with_candles = year >= 2022 or (candle_file["md5Checksum"], queue["md5Checksum"]) != FROZEN_CANDLES
        with_legacy = year == 2026 or legacy["md5Checksum"] != FROZEN_LEGACY
        fingerprint = revision(
            [
                "cloud-year-v2",
                year,
                [(n, drive.archive_files[n]["md5Checksum"]) for n in sources],
                [candle_file["md5Checksum"], queue["md5Checksum"]] if with_candles else [],
                legacy["md5Checksum"] if with_legacy else None,
                [(k, n, signature(k, files)) for k, n, files in parts],
            ]
        )
        name = f"broker_history_{year}.duckdb"
        report_name = f"{year}-coverage.json"
        if (
            name in current
            and report_name in current
            and released.get(str(year))
            == [fingerprint, current[name]["md5Checksum"], current[report_name]["md5Checksum"]]
        ):
            if missing:
                break
            continue
        shards = work / "parts"
        for n in sources:
            with tempfile.TemporaryDirectory(dir=work) as tmp:
                path = Path(tmp) / n
                fetch(drive, drive.archive_files[n], path)
                build_dhan(path, shards)
        if with_candles:
            with tempfile.TemporaryDirectory(dir=work) as tmp:
                tmp = Path(tmp)
                for item in (candle_file, queue):
                    fetch(drive, item, tmp / item["name"])
                build_candles(
                    tmp / candle_file["name"], tmp / queue["name"], shards, session_range=(str(start), str(stop))
                )
        if with_legacy:
            with tempfile.TemporaryDirectory(dir=work) as tmp:
                path = Path(tmp) / legacy["name"]
                fetch(drive, legacy, path)
                build_legacy(path, shards)
        for kind, group, files in parts:
            with tempfile.TemporaryDirectory(dir=work) as tmp:
                paths = []
                for item in files:
                    path = Path(tmp) / group[:10] / item["name"]
                    fetch(drive, item, path)
                    paths.append(path)
                if kind == "quotes":
                    build_quotes(paths, group, shards)
                else:
                    build_extra(paths[0], shards)
        dest = work / name
        extract(shards, year, dest, allow_partial=True)
        report = year_report(dest, year)
        current = drive._list_children(folder)
        book = drive._upload_file(folder, dest, children=current)
        qa = drive._upload_file(folder, report, "application/json", children=current)
        released[str(year)] = [fingerprint, book["md5Checksum"], qa["md5Checksum"]]
        status.update(published_year=year, year_status="partial" if missing else "complete")
        print(f"Published the private {year} release from the original Drive windows and captures.")
        # Record the next year's missing windows immediately after this release.
        if not missing and year < 2026:
            _, _, following = year_plan(year + 1)
            remaining = [
                n.removesuffix(".parquet") + ".zip"
                for n in following
                if n.removesuffix(".parquet") + ".zip" not in drive.archive_files
            ]
            status.update(
                next_year=year + 1,
                current_windows=len(following) - len(remaining),
                required_windows=len(following),
                missing=remaining,
            )
        break
    status_path.write_text(json.dumps(status, indent=2), encoding="utf8")
    drive._upload_file(folder, status_path, "application/json", children=current)


def sync(work, limit):
    live_id = os.environ["CAPTURE_DRIVE_FOLDER_ID"]
    drive = DriveMirror(os.environ["DHAN_STAGING_FOLDER_ID"], work, drive_credentials())
    folder = drive.service.files().get(fileId=live_id, fields="id,parents").execute(num_retries=3)
    siblings = drive._list_children(folder["parents"][0])
    if FOLDER not in siblings:
        print("Waiting for the validated baseline database on Drive.")
        return
    out_id = siblings[FOLDER]["id"]
    current = drive._list_children(out_id)
    if BOOK not in current:
        bootstrap_years(drive, out_id, live_id, work)
        return
    target = work / BOOK
    inputs = remote_inputs(drive, live_id)
    signatures = {(k, n): signature(k, files) for (k, n), files in inputs.items()}
    pointer_name = "combined_history_sync.json"
    pointer = work / pointer_name
    prior = {}
    if pointer_name in current:
        fetch(drive, current[pointer_name], pointer)
        prior = json.loads(pointer.read_bytes())
        yearly_current = (
            prior.get("sync_revision") == SYNC_REVISION
            and prior.get("years_checked")
            and all(
                len(v) == 3
                and current.get(n, {}).get("md5Checksum") == v[1]
                and current.get(n.removeprefix("broker_history_").removesuffix(".duckdb") + "-coverage.json", {}).get(
                    "md5Checksum"
                )
                == v[2]
                for n, v in prior.get("years", {}).items()
            )
        )
        if (
            yearly_current
            and prior.get("database_md5") == current[BOOK]["md5Checksum"]
            and prior.get("inputs") == sorted([k, n, s] for (k, n), s in signatures.items())
        ):
            print("Private database already reflects the current Drive revisions.")
            return
    fetch(drive, current[BOOK], target)
    with duckdb.connect(str(target)) as db:
        init(db)
        known = manifest(db)
        pending = [key for key in sorted(inputs) if known.get(key) != signatures[key]]
        # Include both the ongoing Upstox stream and historical Dhan revisions each run.
        quote_keys = [k for k in pending if k[0] == "quotes"]
        history = sorted((k for k in pending if k[0] == "rolling"), key=lambda k: window_order(k[1]))
        other_keys = history + [k for k in pending if k[0] not in ("quotes", "rolling")]
        first_quotes = max(1, limit // 2)
        chosen = (quote_keys[:first_quotes] + other_keys + quote_keys[first_quotes:])[:limit]
        for kind, name in chosen:
            with tempfile.TemporaryDirectory(dir=work) as tmp:
                tmp = Path(tmp)
                files = []
                for item in inputs[kind, name]:
                    dest = tmp / name[:10] / item["name"]
                    fetch(drive, item, dest)
                    files.append(dest)
                shards = tmp / "shards"
                if kind == "rolling":
                    build_dhan(files[0], shards)
                elif kind == "quotes":
                    build_quotes(files, name, shards)
                else:
                    build_extra(files[0], shards)
                load(db, shards)
                db.execute("INSERT OR REPLACE INTO drive_inputs VALUES (?,?,?)", [kind, name, signatures[kind, name]])
        if chosen:
            resolve_expiries(db)
        known = manifest(db)
        db.execute("CHECKPOINT")
    # No reader observes a half-built database. Publish only after close and checksum verification.
    if drive._list_children(out_id)[BOOK]["md5Checksum"] != current[BOOK]["md5Checksum"]:
        raise RuntimeError("Baseline changed during sync; retry from its new revision")
    book = drive._upload_file(out_id, target, children=current) if chosen else current[BOOK]
    releases, years_checked = publish_years(
        drive, out_id, current, work, target, prior.get("years", {}), known, signatures
    )
    pointer.write_text(
        json.dumps(
            dict(
                sync_revision=SYNC_REVISION,
                database_md5=book["md5Checksum"],
                years=releases,
                years_checked=years_checked,
                inputs=sorted([k, n, s] for (k, n), s in known.items()),
            )
        ),
        encoding="utf8",
    )
    drive._upload_file(out_id, pointer, "application/json", children=current)
    print("Committed source revisions:", len(chosen), "; pending at listing:", len(pending) - len(chosen))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--limit", type=int, default=16)
    parser.add_argument("--stamp-db", type=Path)
    parser.add_argument("--dhan", type=Path)
    parser.add_argument("--upstox", type=Path)
    args = parser.parse_args()
    if args.stamp_db:
        if not args.dhan or not args.upstox:
            parser.error("--stamp-db requires both input directories")
        stamp_local(args.stamp_db, args.dhan, args.upstox)
    else:
        if args.limit < 1:
            parser.error("--limit must be positive")
        with tempfile.TemporaryDirectory() as temp:
            sync(Path(temp), args.limit)
