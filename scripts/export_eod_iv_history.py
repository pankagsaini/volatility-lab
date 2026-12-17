"""Export native Dhan IV from the last trading minute of each completed session."""
import argparse
from concurrent.futures import ThreadPoolExecutor
from datetime import date
import json
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from scripts import dhan_options_downloader as dhan
from scripts import download_secondary_atm_history as secondary
from scripts import dhan_chart_history as chart
from scripts.export_secondary_atm_history import STRIKE_STEPS, listed_expiries


def schedule_metadata():
    listed = chart.listed_expiries()
    for family, values in listed_expiries().items():
        if family != "SENSEX_MONTH":
            listed[family.split("_")[0]] = values
    return {s: sorted(dates) for s, dates in listed.items()}


def build(primary, extra, since, through):
    jobs = []
    symbols = {}
    primary_calendar = chart.listed_expiries()
    for symbol, (cycle, step, _) in chart.SYMBOL_SPEC.items():
        symbols[symbol] = {}
        for a, b in dhan.windows(dhan.START, dhan.END):
            if b > since and a <= through:
                jobs.append((symbol, primary / f"{symbol}_{a}_{b}.zip", a, b,
                             primary_calendar[symbol], cycle, step, dhan.series(symbol, a, b, False)))
    calendar = listed_expiries()
    for family in secondary.FAMILIES:
        if family == "SENSEX_MONTH":
            continue
        symbol, cycle = family.split("_")
        symbols[symbol] = {}
        for a, b in dhan.windows(secondary.START, secondary.END):
            if b > since and a <= through:
                jobs.append((symbol, extra / f"{family}_{a}_{b}.zip", a, b, calendar[family],
                             cycle, STRIKE_STEPS[symbol], secondary.selectors(family, a, b)))
    def extract(job):
        symbol, path, a, b, expiries, cycle, step, requests = job
        rows = chart.selected_window_observations(path, str(a), str(b), expiries, cycle, step, requests, closing=True)
        return symbol, {d: v for d, v in rows if str(since) <= d <= str(through)}
    with ThreadPoolExecutor(max_workers=3) as pool:
        for symbol, rows in pool.map(extract, jobs):
            symbols[symbol].update(rows)
    return {"schema": 1, "source": "Dhan closing-minute IV", "listed": schedule_metadata(), "series": {
        s: sorted(by_day.items()) for s, by_day in symbols.items()}}


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("primary", type=Path)
    p.add_argument("secondary", type=Path)
    p.add_argument("--since", required=True, type=date.fromisoformat)
    p.add_argument("--through", required=True, type=date.fromisoformat)
    p.add_argument("--output", required=True, type=Path)
    args = p.parse_args()
    result = build(args.primary, args.secondary, args.since, args.through)
    args.output.write_text(json.dumps(result, separators=(",", ":"), allow_nan=False), encoding="utf-8")
    print({s: len(rows) for s, rows in result["series"].items()})
