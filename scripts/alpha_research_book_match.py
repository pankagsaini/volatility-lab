"""Match previously recorded calendar trades to contemporaneous sized books in one capture."""

from collections import defaultdict
from datetime import timedelta
from pathlib import Path
import argparse
import csv
import gzip
import duckdb


def audit(db, entries, expiries, target):
    dates = defaultdict(list)
    with open(expiries, newline="") as source:
        for row in csv.DictReader(source):
            dates[row["symbol"]].append(row["expiry"])
    with duckdb.connect(str(db), read_only=True) as conn:
        rows = conn.sql("""
            SELECT symbol,expiry,strike,side,bid,ask,bid_qty,ask_qty,source_file,
                   make_timestamp(captured_us)+interval '330 minutes' AS observed
            FROM quotes
            WHERE NOT received_only AND capture_status='complete' AND captured_us-book_time_us BETWEEN 0 AND 2000000
              AND bid>0 AND ask>=bid AND strftime(observed,'%H:%M') IN ('09:20','12:32','15:15')
            ORDER BY captured_us
        """).fetchall()
    books = defaultdict(dict)
    for sym, exp, k, side, bid, ask, bs, aws, file, at in rows:
        key = (sym, str(at.date()), at.hour * 60 + at.minute)
        books[key].setdefault(file, {})[exp, k, side] = (bid, ask, bs, aws, at)
    with gzip.open(entries, "rt", newline="") as src, open(target, "w", newline="") as dest:
        writer = csv.writer(dest)
        writer.writerow(
            [
                "strategy",
                "symbol",
                "day",
                "entry_book",
                "exit_book",
                "paired",
                "entry_cost_vs_mark",
                "exit_cost_vs_mark",
            ]
        )
        for row in csv.DictReader(src):
            if float(row["factor"]) != 1 or row["status"] != "closed":
                continue
            sym, ex = row["symbol"], row["expiry"]
            # The exact next expiry used by the audited schedule.
            following = next(d for d in dates[sym] if d > ex)
            legs = [leg.split("/") for leg in row["legs"].split("|")]
            costs = []
            for endpoint, day, direction in (("entry", row["day"], 1), ("exit", row["exit_day"], -1)):
                marks = list(map(float, row[endpoint + "_marks"].split("|")))
                minute = int(float(row[endpoint + "_minute"]))
                captures = books.get((sym, day, minute), {})
                cost = None
                for snapshot in captures.values():
                    selected = [snapshot.get((ex if o == "1" else following, float(k), s)) for o, s, k, n in legs]
                    if not all(selected):
                        continue
                    if max(v[4] for v in selected) - min(v[4] for v in selected) > timedelta(seconds=2):
                        continue
                    amounts = [direction * int(n) * int(float(row["lot"])) for _, _, _, n in legs]
                    if any((v[3] if q > 0 else v[2]) < abs(q) for q, v in zip(amounts, selected)):
                        continue
                    cost = sum(q * ((v[1] if q > 0 else v[0]) - m) for q, v, m in zip(amounts, selected, marks))
                    break
                costs.append(cost)
            writer.writerow(
                [
                    row["strategy"],
                    sym,
                    row["day"],
                    costs[0] is not None,
                    costs[1] is not None,
                    all(x is not None for x in costs),
                    *costs,
                ]
            )


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    for key in ("db", "entries", "expiries", "target"):
        p.add_argument(key, type=Path)
    audit(**vars(p.parse_args()))
