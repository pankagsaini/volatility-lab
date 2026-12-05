"""Create a private calendar-year database once both indices have all overlapping Dhan windows."""

import argparse
import hashlib
from datetime import date
import json
import os
from pathlib import Path
import sys
import tempfile

import duckdb
import pyarrow.compute as pc
import pyarrow.parquet as pq

# The standalone Dhan downloader also serves the hosted backfill workflow.
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from broker_history_database import init, load, resolve_expiries
from broker_history_store import COLUMNS, START, day_start, revision, write_shard
from dhan_options_downloader import START as FIRST, END, SYMBOLS, windows


def year_plan(year):
    first = max(date(year, 1, 1), FIRST)
    stop = min(date(year + 1, 1, 1), END)
    if stop <= first:
        raise ValueError("year outside the historical download plan")
    required = [f"{s}_{a}_{b}.parquet" for a, b in windows(FIRST, END) if a < stop and b > first for s in SYMBOLS]
    return first, stop, required


def scope_table(db, year, present):
    first, stop, required = year_plan(year)
    missing = [n.removesuffix(".parquet") + ".zip" for n in required if n not in present]
    db.execute(
        """CREATE TABLE release_scope AS SELECT ?::INTEGER AS year,?::DATE AS first_ist,
        ?::DATE AS end_exclusive_ist,? AS verified_dhan_windows,? AS required_dhan_windows,? AS status""",
        [year, first, stop, len(present), len(required), "partial" if missing else "complete"],
    )
    db.execute("CREATE TABLE missing_dhan_windows AS SELECT unnest(?::VARCHAR[]) AS archive_name", [missing])


def extract(root, year, dest, allow_partial=False):
    first, stop, required = year_plan(year)
    missing = [
        n for n in required if not all((root / k / n).is_file() for k in ("rolling", "dhan_coverage", "dhan_spot"))
    ]
    present = [n for n in required if n not in missing]
    if not present or (missing and not allow_partial):
        raise ValueError("Waiting for verified windows: " + ", ".join(missing))
    dest.parent.mkdir(parents=True, exist_ok=True)
    lo, hi = day_start(str(first)), day_start(str(stop))
    with tempfile.TemporaryDirectory(dir=dest.parent) as scratch:
        tmp = Path(scratch)
        for kind in COLUMNS:
            for p in sorted((root / kind).glob("*.parquet")):
                if kind in ("rolling", "dhan_coverage", "dhan_spot") and p.name not in present:
                    continue
                reader = pq.ParquetFile(p)
                try:
                    meta = reader.metadata
                    sig = meta.metadata[b"input_sha256"].decode()
                    col = {
                        "candles": "minute",
                        "rolling": "minute",
                        "chain_oi": "minute",
                        "dhan_spot": "minute",
                        "quotes": "captured_us",
                        "forwards": "received_us",
                    }.get(kind)
                    low, high = (lo * 1000000, hi * 1000000) if kind in ("quotes", "forwards") else (lo, hi)
                    selected = []
                    if col:
                        slot = reader.schema_arrow.names.index(col)
                        for i in range(meta.num_row_groups):
                            stat = meta.row_group(i).column(slot).statistics
                            if not stat or not stat.has_min_max or (stat.max >= low and stat.min < high):
                                selected.append(i)
                        if not selected:
                            continue

                    def produce(write, stats):
                        for batch in reader.iter_batches(row_groups=selected if col else None):
                            if col:
                                times = batch.column(col)
                                batch = batch.filter(pc.and_(pc.greater_equal(times, low), pc.less(times, high)))
                            if kind == "session_calendar":
                                sessions = batch.column("session_day")
                                batch = batch.filter(
                                    pc.and_(pc.greater_equal(sessions, str(first)), pc.less(sessions, str(stop)))
                                )
                            if batch.num_rows:
                                write(batch.columns)

                    write_shard(tmp, kind, p.stem, revision(["year-v1", year, sig]), produce)
                finally:
                    reader.close()
        book = tmp / "year.duckdb"
        with duckdb.connect(str(book)) as db:
            init(db)
            load(db, tmp)
            resolve_expiries(db)
            scope_table(db, year, present)
            db.execute("CHECKPOINT")
        with duckdb.connect(str(book), read_only=True) as db:
            earliest, latest, syms = db.execute(
                "SELECT min(minute),max(minute),count(distinct symbol) FROM rolling"
            ).fetchone()
            if not (syms >= 1 and earliest is not None and lo <= earliest <= latest < hi):
                raise ValueError("unexpected yearly release bounds")
        os.replace(book, dest)


def copy_year(source, dest, year, present):
    """Copy the year from a closed, validated baseline with the original source multiplicities."""
    first, stop, required = year_plan(year)
    lo, hi = day_start(str(first)), day_start(str(stop))
    with duckdb.connect(str(dest)) as db:
        init(db)
        quoted = str(source.resolve()).replace("'", "''")
        db.execute(f"ATTACH '{quoted}' AS baseline (READ_ONLY)")
        for kind in COLUMNS:
            conditions, params = [], []
            if kind in ("rolling", "dhan_spot", "dhan_coverage"):
                conditions.append("shard IN (SELECT unnest(?))")
                params.append(present)
            clock = {
                "rolling": "minute",
                "chain_oi": "minute",
                "dhan_spot": "minute",
                "candles": "minute",
                "quotes": "captured_us",
                "forwards": "received_us",
            }.get(kind)
            if clock:
                scale = 1000000 if clock.endswith("_us") else 1
                conditions.append(f"{clock}>=? AND {clock}<?")
                params.extend([lo * scale, hi * scale])
            if kind == "session_calendar":
                conditions.append("session_day>=? AND session_day<?")
                params.extend([str(first), str(stop)])
            where = " WHERE " + " AND ".join(conditions) if conditions else ""
            db.execute(f"INSERT INTO {kind} SELECT * FROM baseline.{kind}" + where, params)
            db.execute(
                f"""INSERT INTO imported_shards
                SELECT ?,r.shard,i.input_sha,sum(r.copies),count(*),i.counts
                FROM {kind} r JOIN baseline.imported_shards i ON i.shard=r.shard AND i.kind=?
                GROUP BY r.shard,i.input_sha,i.counts""",
                [kind, kind],
            )
        db.execute("""INSERT INTO observed_contract_sessions SELECT DISTINCT symbol,expiry,strike,side,instrument,
              (captured_us // 1000000 + 19800) // 86400,shard FROM quotes""")
        db.execute(
            "INSERT INTO expiry_links SELECT * FROM baseline.expiry_links WHERE session_day>=? AND session_day<?",
            [first, stop],
        )
        scope_table(db, year, present)
        db.execute("CHECKPOINT")
    with duckdb.connect(str(dest), read_only=True) as db:
        n, min_t, max_t = db.execute("SELECT count(DISTINCT shard),min(minute),max(minute) FROM rolling").fetchone()
        if n > len(present) or min_t is None or not lo <= min_t <= max_t < hi:
            raise ValueError("Incomplete yearly copy")


def year_report(book, year):
    first, stop, required = year_plan(year)
    with duckdb.connect(str(book), read_only=True) as db:

        def rows(sql):
            q = db.execute(sql)
            return [dict(zip((d[0] for d in q.description), r)) for r in q.fetchall()]

        report = {
            "file": book.name,
            "bytes": book.stat().st_size,
            "start_inclusive_ist": str(first),
            "end_exclusive_ist": str(stop),
            "overlapping_dhan_windows": len(required),
            "validated_windows": db.execute("SELECT verified_dhan_windows FROM release_scope").fetchone()[0],
            "status": db.execute("SELECT status FROM release_scope").fetchone()[0],
            "missing_windows": [
                r[0]
                for r in db.execute("SELECT archive_name FROM missing_dhan_windows ORDER BY archive_name").fetchall()
            ],
            "raw_by_symbol": rows(
                "SELECT symbol,count(*) raw_option_records,count_if(iv>0) positive_leg_iv,count(DISTINCT (minute+19800)//86400) option_sessions FROM rolling GROUP BY symbol ORDER BY symbol"
            ),
            "research": rows(
                "SELECT symbol,count(*) unambiguous_option_minutes,count(iv_pct) positive_reported_iv FROM dhan_rolling_minutes GROUP BY symbol ORDER BY symbol"
            ),
            "conflicts": rows(
                "SELECT symbol,count(*) conflicting_keys,sum(variants) differing_records FROM rolling_conflicts GROUP BY symbol ORDER BY symbol"
            ),
            "books": rows(
                "SELECT symbol,count(*) observations,count_if(valid_book) sized_books,count_if(valid_book AND fresh_exchange_time) sized_books_with_feed_time FROM upstox_chain_observations GROUP BY symbol ORDER BY symbol"
            ),
            "expiry_links": db.execute("SELECT count(*) FROM expiry_links").fetchone()[0],
            "iv_unit": "percent",
            "missing_policy": "Absent depth, uncertified fixed expiries and unavailable OTM IV remain null.",
        }
    with book.open("rb") as stream:
        report["sha256"] = hashlib.file_digest(stream, "sha256").hexdigest()
    dest = book.with_name(f"{year}-coverage.json")
    dest.write_text(json.dumps(report, indent=2), encoding="utf8")
    return dest


def publish_years(drive, folder, current, work, baseline, previous, known, remote):
    releases = dict(previous)
    with duckdb.connect(str(baseline), read_only=True) as db:
        inputs = {
            (k, n): sha for k, n, sha in db.execute("SELECT kind,shard,input_sha FROM imported_shards").fetchall()
        }
    for year in range(FIRST.year, END.year + 1):
        _, _, required = year_plan(year)
        present = [
            n
            for n in required
            if all((kind, n) in inputs for kind in ("rolling", "dhan_spot", "dhan_coverage"))
            and ("rolling", n[:-8]) in remote
            and known.get(("rolling", n[:-8])) == remote["rolling", n[:-8]]
        ]
        if not present:
            return releases, True

        def relevant(kind, name):
            if kind in ("rolling", "dhan_spot", "dhan_coverage"):
                return name in present
            if kind in ("quotes", "forwards", "session_calendar", "chain_oi") and not name.startswith("legacy_"):
                return name.startswith(str(year) + "-")
            if kind == "candles" and name[:4].isdigit():
                return name.startswith(str(year) + "-")
            return True

        fingerprint = revision(
            ["annual-release-v3", year, sorted((k, n, s) for (k, n), s in inputs.items() if relevant(k, n))]
        )
        name = f"broker_history_{year}.duckdb"
        report_name = f"{year}-coverage.json"
        if (
            name in current
            and report_name in current
            and releases.get(name) == [fingerprint, current[name]["md5Checksum"], current[report_name]["md5Checksum"]]
        ):
            if len(present) < len(required):
                return releases, True
            continue
        dest = work / name
        copy_year(baseline, dest, year, present)
        item = drive._upload_file(folder, dest, children=current)
        report = drive._upload_file(folder, year_report(dest, year), "application/json", children=current)
        releases[name] = [fingerprint, item["md5Checksum"], report["md5Checksum"]]
        print(f"Published verified {year} database.")
        return releases, False  # Bound annual file transfers to one per run.
    return releases, True


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--shards", type=Path, required=True)
    parser.add_argument("--year", type=int, required=True)
    parser.add_argument("--db", type=Path, required=True)
    parser.add_argument(
        "--allow-partial",
        action="store_true",
        help="Include verified windows and list the remaining gaps in the file and its coverage report",
    )
    args = parser.parse_args()
    extract(args.shards, args.year, args.db, args.allow_partial)
