"""Build an isolated private comparison database from signed broker receipts."""
import argparse
from pathlib import Path

import duckdb

from broker_history_database import init, load, resolve_expiries
from broker_history_store import SYMBOLS, build_dhan, build_pilot_evidence, build_quotes


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    inputs = parser.add_mutually_exclusive_group(required=True)
    inputs.add_argument("--pilot", type=Path, help="Directory containing both November pilot ZIPs")
    inputs.add_argument("--window", type=Path, nargs="+", help="Verified-format production window ZIPs")
    parser.add_argument("--start", default="2026-11-16", help="First capture date, inclusive")
    parser.add_argument("--end", default="2026-11-23", help="Last capture date, inclusive")
    parser.add_argument("--captures", required=True, type=Path)
    parser.add_argument("--output", required=True, type=Path, help="New private scratch directory")
    args = parser.parse_args()
    args.output.mkdir(parents=True, exist_ok=False)
    shards = args.output / "shards"
    if args.pilot:
        for symbol in SYMBOLS:
            build_pilot_evidence(args.pilot / f"{symbol}_2026-11-16_2026-11-24.zip", shards)
    else:
        for window in args.window:
            build_dhan(window, shards)
    by_day = {}
    for path in args.captures.glob("*_snapshot_*.json.gz"):
        day = path.name[:10]
        if args.start <= day <= args.end:
            by_day.setdefault(day, []).append(path)
    if not by_day:
        raise ValueError("No overlapping capture dates found")
    for day, paths in sorted(by_day.items()):
        build_quotes(paths, day, shards)
    with duckdb.connect(str(args.output / "overlap.duckdb")) as db:
        init(db)
        load(db, shards)
        resolve_expiries(db)


if __name__ == "__main__":
    main()
