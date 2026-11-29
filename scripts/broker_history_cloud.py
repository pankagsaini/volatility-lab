"""Maintain the private combined database from new broker captures using Drive only."""

import argparse
from collections import defaultdict
import hashlib
import json
import os
from pathlib import Path
import re
import tempfile

import duckdb

from broker_history_year import extract, publish_years, year_plan, year_report
from broker_history_database import init, load, resolve_expiries
from broker_history_store import build_dhan, build_extra, build_quotes, quote_revision, window_order
from dhan_options_downloader import DriveMirror, drive_credentials

SYNC_REVISION = "broker-history-oi-v1"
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


def remote_inputs(drive, live_id):
    entries = drive._list_children(live_id)
    result = {}
    for name, item in drive.archive_files.items():
        if re.fullmatch(r"(NIFTY|BANKNIFTY)_\d{4}-\d\d-\d\d_\d{4}-\d\d-\d\d\.zip", name):
            result["rolling", name[:-4]] = [item]
    for name, item in entries.items():
        if re.fullmatch(r"\d{4}-\d\d-\d\d_snapshot_[^/]+\.json\.gz", name):
            result.setdefault(("quotes", name[:10]), []).append(item)
        if re.fullmatch(r"\d{4}-\d\d-\d\d_1minute_consolidated_[^/]+\.json\.gz", name):
            result["candles", name] = [item]
    if "historical_candles" in entries:
        for day, item in drive._list_children(entries["historical_candles"]["id"]).items():
            if re.fullmatch(r"\d{4}-\d\d-\d\d", day) and item["mimeType"] == drive.FOLDER_MIME:
                for name, child in drive._list_children(item["id"]).items():
                    if name.endswith((".zip", ".json.gz")):
                        result["candles", day + "_" + name] = [child]
    return result


def signature(kind, files):
    if kind == "quotes":
        return quote_revision(sorted((f["name"], f["md5Checksum"]) for f in files))
    return files[0]["md5Checksum"]


def fetch(drive, item, destination):
    drive._download_file(item["id"], destination)
    if destination.stat().st_size != int(item["size"]) or md5(destination) != item["md5Checksum"]:
        raise ValueError("Drive file changed in transit: " + destination.name)


def bootstrap_first_year(drive, folder, work):
    # The audited frozen Upstox minute archives start in 2022. The 2021 slice is entirely Dhan.
    year = 2021
    _, _, required = year_plan(year)
    name = f"broker_history_{year}.duckdb"
    report_name = f"{year}-coverage.json"
    current = drive._list_children(folder)
    if name in current and report_name in current:
        print("The first calendar year is available on Drive.")
        return
    sources = [n.removesuffix(".parquet") + ".zip" for n in required]
    if any(n not in drive.archive_files for n in sources):
        print("Waiting for the first calendar year's verified source windows.")
        return
    for n in sources:
        path = work / n
        fetch(drive, drive.archive_files[n], path)
        build_dhan(path, work / "shards")
    dest = work / name
    extract(work / "shards", year, dest)
    report = year_report(dest, year)
    # A local initial import can finish syncing during this one-time build.
    current = drive._list_children(folder)
    if name in current and report_name in current:
        return
    drive._upload_file(folder, dest, children=current)
    drive._upload_file(folder, report, "application/json", children=current)
    print("Published the verified first calendar year directly from the private Drive archives.")


def sync(work, limit):
    live_id = os.environ["PAPER_DRIVE_FOLDER_ID"]
    drive = DriveMirror(os.environ["DHAN_STAGING_FOLDER_ID"], work, drive_credentials())
    folder = drive.service.files().get(fileId=live_id, fields="id,parents").execute(num_retries=3)
    siblings = drive._list_children(folder["parents"][0])
    if FOLDER not in siblings:
        print("Waiting for the validated baseline database on Drive.")
        return
    out_id = siblings[FOLDER]["id"]
    current = drive._list_children(out_id)
    if BOOK not in current:
        bootstrap_first_year(drive, out_id, work)
        print("Waiting for the validated baseline database on Drive.")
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
