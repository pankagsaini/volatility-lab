"""Create a private calendar-year database once both indices have all overlapping Dhan windows."""

import argparse
from datetime import date
import json
import os
from pathlib import Path
import tempfile

import duckdb
import pyarrow.compute as pc
import pyarrow.parquet as pq

from broker_history_database import init, load, resolve_expiries
from broker_history_store import COLUMNS, START, day_start, revision, write_shard
from dhan_options_downloader import START as FIRST, END, SYMBOLS, windows


def extract(root, year, dest):
    first = max(date(year, 1, 1), FIRST)
    stop = min(date(year + 1, 1, 1), END)
    if stop <= first:
        raise ValueError("year outside the historical download plan")
    required = [f"{s}_{a}_{b}.parquet" for a, b in windows(FIRST, END) if a < stop and b > first for s in SYMBOLS]
    missing = [
        n for n in required if not all((root / k / n).is_file() for k in ("rolling", "dhan_coverage", "dhan_spot"))
    ]
    if missing:
        raise ValueError("Waiting for verified windows: " + ", ".join(missing))
    dest.parent.mkdir(parents=True, exist_ok=True)
    lo, hi = day_start(str(first)), day_start(str(stop))
    with tempfile.TemporaryDirectory(dir=dest.parent) as scratch:
        tmp = Path(scratch)
        for kind in COLUMNS:
            for p in sorted((root / kind).glob("*.parquet")):
                if kind in ("rolling", "dhan_coverage", "dhan_spot") and p.name not in required:
                    continue
                reader = pq.ParquetFile(p)
                try:
                    meta = reader.metadata
                    sig = meta.metadata[b"input_sha256"].decode()
                    col = {
                        "candles": "minute",
                        "rolling": "minute",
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
            db.execute(
                "CREATE TABLE release_scope(year INTEGER, first_ist DATE, end_exclusive_ist DATE, verified_dhan_windows INTEGER)"
            )
            db.execute("INSERT INTO release_scope VALUES (?,?,?,?)", [year, first, stop, len(required)])
            db.execute("CHECKPOINT")
        with duckdb.connect(str(book), read_only=True) as db:
            earliest, latest, syms = db.execute(
                "SELECT min(minute),max(minute),count(distinct symbol) FROM rolling"
            ).fetchone()
            if not (syms == 2 and lo <= earliest <= latest < hi):
                raise ValueError("unexpected yearly release bounds")
        os.replace(book, dest)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--shards", type=Path, required=True)
    parser.add_argument("--year", type=int, required=True)
    parser.add_argument("--db", type=Path, required=True)
    args = parser.parse_args()
    extract(args.shards, args.year, args.db)
