"""Verify the private Dhan bundles and export the lab's 15:15 non-expiring ATM series."""
import argparse
import csv
from datetime import date
from hashlib import sha256
from io import BytesIO
import json
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from scripts.dhan_chart_history import selected_window_observations
from scripts.download_secondary_atm_history import END, FAMILIES, START, selectors
from scripts.dhan_options_downloader import windows

STRIKE_STEPS = {"SENSEX": 100, "FINNIFTY": 50, "MIDCPNIFTY": 25}


def listed_expiries():
    dates = {family: set() for family in FAMILIES}
    with Path(__file__).with_name("secondary-chart-expiries.csv").open(newline="") as source:
        for row in csv.DictReader(source):
            dates[row["family"]].add(row["expiry"])
    return dates


def extract_window(path, family, start, end, expiry_days):
    symbol, cycle = family.split("_")
    rows = list(selected_window_observations(
        path, str(start), str(end), expiry_days, cycle, STRIKE_STEPS[symbol], selectors(family, start, end)))
    return sorted(rows)


def export(archive):
    dates = listed_expiries()
    series = {family: [] for family in FAMILIES}
    digests = {}
    for start, end in windows(START, END):
        for family in FAMILIES:
            path = archive / f"{family}_{start}_{end}.zip"
            raw = path.read_bytes()
            # Drive may stream files. Hash and verify the same bytes in one read.
            with BytesIO(raw) as bundle:
                bundle.name = path.name
                series[family].extend(extract_window(bundle, family, start, end, dates[family]))
            digests[path.name] = sha256(raw).hexdigest()
    return {"provider": "Dhan", "minute_ist": "15:15", "start": str(START),
            "end_exclusive": str(END), "sha256": digests, "series": series}


def seed_publication(publication, series):
    for symbol, family in (("SENSEX", "SENSEX_WEEK"), ("FINNIFTY", "FINNIFTY_MONTH"),
                           ("MIDCPNIFTY", "MIDCPNIFTY_MONTH")):
        entry = publication["indices"][symbol]
        by_day = {day: [day, iv, "dhan_historical"] for day, iv in series[family]}
        for day, iv, source in entry.get("atm_iv_history", []):
            if source == "upstox_live" or not START <= date.fromisoformat(day) < END:
                by_day[day] = [day, iv, source]
        entry["atm_iv_history"] = [by_day[day] for day in sorted(by_day)]


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("archive", type=Path)
    parser.add_argument("--publication", type=Path, required=True)
    args = parser.parse_args()
    result = export(args.archive)
    report = args.archive / "verified-atm-1515.json"
    report.with_suffix(".tmp").write_text(json.dumps(result, separators=(",", ":"), allow_nan=False), encoding="utf-8")
    report.with_suffix(".tmp").replace(report)
    baseline = json.loads(args.publication.read_bytes())
    seed_publication(baseline, result["series"])
    args.publication.write_bytes(json.dumps(baseline, separators=(",", ":"), allow_nan=False).encode())
    for family, values in result["series"].items():
        print(family, len(values), values[-1:] if values else [])
