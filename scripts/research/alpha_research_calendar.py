"""Scheduled expiry identity and one-lot sizing for the research replay."""

from bisect import bisect_left
from collections import defaultdict
from datetime import date, timedelta
from functools import lru_cache
import gzip
import json
import sqlite3
import zipfile

from scripts.research.alpha_research_extract import BASE
from volatility_lab.core.market_calendar import HOLIDAYS

EARLY_CLOSURES = set(
    map(
        date.fromisoformat,
        (
            "2021-12-25",
            "2022-01-26",
            "2022-03-01",
            "2022-03-18",
            "2022-04-14",
            "2022-04-15",
            "2022-05-03",
            "2022-08-09",
            "2022-08-15",
            "2022-08-31",
            "2022-10-05",
            "2022-10-24",
            "2022-10-26",
            "2022-11-08",
        ),
    )
)
ONE_DAY = timedelta(days=1)


def session_before_or_on(day):
    while day.weekday() >= 5 or day in HOLIDAYS or day in EARLY_CLOSURES:
        day -= ONE_DAY
    return day


def lot(symbol, expiry):
    if symbol == "BANKNIFTY":
        if expiry < "2023-07-01":
            return 25
        if expiry < "2025-02-01":
            return 15
        if expiry < "2025-07-01":
            return 30
        if expiry < "2026-01-01":
            return 35
        return 30
    if expiry < "2024-04-26":
        return 50
    if expiry < "2025-01-01" or expiry == "2025-01-30":
        return 25
    return 75 if expiry < "2026-01-01" else 65


@lru_cache
def contract_reference():
    listings = {}
    sizes = defaultdict(set)
    with sqlite3.connect("file:" + str(BASE / "queue.sqlite") + "?mode=ro", uri=True) as db:
        rows = db.execute(
            "select kind,file,meta from jobs where kind in ('expiries','contracts') and state='done'"
        ).fetchall()
    with zipfile.ZipFile(BASE / "backtest_1minute_5year_archive.zip") as archive:
        for kind, name, meta in rows:
            symbol = json.loads(meta)["symbol"]
            records = json.loads(gzip.decompress(archive.read(name)))["data"]
            if kind == "expiries":
                dates = sorted(date.fromisoformat(x[:10]) for x in records)
                if symbol == "BANKNIFTY":
                    dates = list({d.strftime("%Y-%m"): d for d in dates}.values())
                listings[symbol] = dates
            else:
                for row in records:
                    expiry = str(row.get("expiry", ""))[:10]
                    size = row.get("lot_size")
                    if size and row.get("instrument_type") in ("CE", "PE"):
                        sizes[symbol, expiry].add(int(size))
    return listings, sizes


@lru_cache
def scheduled(symbol):
    inferred = []
    start, end = date(2021, 11, 1), date(2027, 2, 1)
    day = start
    while day < end:
        weekday = 1 if day >= date(2025, 9, 1) else 3
        if symbol == "BANKNIFTY" and date(2024, 3, 1) <= day < date(2025, 1, 1):
            weekday = 2
        if day.weekday() == weekday and (symbol == "NIFTY" or (day + timedelta(days=7)).month != day.month):
            inferred.append(session_before_or_on(day))
        day += ONE_DAY
    known = contract_reference()[0][symbol]
    return sorted(set(d for d in inferred if d < known[0] or d > known[-1]) | set(known))


def front_next(symbol, day):
    calendar = scheduled(symbol)
    i = bisect_left(calendar, day)
    return calendar[i : i + 2]


def units(symbol, expiry):
    values = contract_reference()[1].get((symbol, expiry.isoformat()), set())
    if len(values) > 1:
        return 0
    return next(iter(values)) if values else lot(symbol, expiry.isoformat())
