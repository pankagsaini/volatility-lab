"""Offline daily chart observations in Dhan's native IV units (percent)."""
import argparse
import csv
from datetime import date, timedelta
from hashlib import file_digest, sha256
import json
from pathlib import Path
import sys
import zipfile

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from volatility_lab.storage.unified_history import SEED_FIRST, SEED_END, SYMBOL_SPEC, _anchor, _center, positive

SCHEMA = 'nonexpiring-atm-1515-v2'
EXPIRIES = Path(__file__).with_name("chart-expiries.csv")


def listed_expiries():
    with EXPIRIES.open(encoding="utf-8", newline="") as source:
        calendar = {symbol: set() for symbol in SYMBOL_SPEC}
        for row in csv.DictReader(source):
            calendar[row["symbol"]].add(row["expiry"])
    return calendar


def paired_iv(call, put, step):
    if not call or not put:
        return None
    strike, spot, iv = call
    put_strike, put_spot, put_iv = put
    if (not all(positive(x) for x in (*call, *put)) or strike != put_strike
            or strike != _center(spot, step) or strike != _center(put_spot, step)):
        return None
    return (iv + put_iv) / 2


def window_observations(path, symbol, start, end, expiries):
    from scripts import dhan_options_downloader as dhan

    cycle, step, _ = SYMBOL_SPEC[symbol]
    requests = dhan.series(symbol, date.fromisoformat(start), date.fromisoformat(end), False)
    return selected_window_observations(path, start, end, expiries, cycle, step, requests)


def selected_window_observations(path, start, end, expiries, cycle, step, requests, *, closing=False):
    from scripts import dhan_options_downloader as dhan

    from volatility_lab.core.market_calendar import session_window

    minutes = {}
    day = date.fromisoformat(start)
    while day < date.fromisoformat(end):
        if closing:
            window = session_window(day)
            target = window[1] - timedelta(minutes=1) if window else None
        else:
            target = _anchor(str(day))
        if target is not None:
            minutes[int(target.timestamp())] = str(day)
        day += timedelta(days=1)
    selected = {f"{cycle}_{ordinal}_ATM_{side}" for ordinal in (1, 2) for side in ("CALL", "PUT")}
    legs = {}
    with zipfile.ZipFile(path) as archive:
        manifest = json.loads(archive.read("manifest.json"))
        for key, endpoint, request in requests:
            if key != "spot" and key not in selected:
                continue
            raw = archive.read(key + ".json")
            if sha256(raw).hexdigest() != manifest["sha256"][key]:
                raise ValueError(f"Archived member checksum mismatch: {path.name}/{key}")
            body = json.loads(raw)
            if (body["provider"], body["endpoint"], body["request"]) != ("Dhan", endpoint, request):
                raise ValueError(f"Archived member request mismatch: {path.name}/{key}")
            data, _ = dhan.normalize_candles(body["response"], endpoint, request)
            observations = {}
            for i, minute in enumerate(data["timestamp"]):
                day = minutes.get(minute)
                if day:
                    if key == "spot":
                        observations[day] = True
                    elif (all(positive(data[k][i]) for k in ("volume", "low", "close", "high"))
                          and data["low"][i] <= data["close"][i] <= data["high"][i]):
                        observations[day] = tuple(data[k][i] for k in ("strike", "spot", "iv"))
            legs[key] = observations

    # Cash index candles may stop before derivatives close. Each option leg carries
    # its own underlying spot and must independently confirm the same ATM strike.
    dates = minutes.values() if closing else legs["spot"]
    for day in dates:
        ordinal = 2 if day in expiries else 1
        prefix = f"{cycle}_{ordinal}_ATM_"
        value = paired_iv(legs[prefix + "CALL"].get(day), legs[prefix + "PUT"].get(day), step)
        if value is not None:
            yield day, round(value, 6)


def export(directory, inventory):
    from scripts import dhan_options_downloader as dhan

    expiries = listed_expiries()
    records = inventory["files"]
    expected = {f"{symbol}_{start}_{end}.zip" for symbol in SYMBOL_SPEC
                for start, end in dhan.windows(dhan.START, dhan.END)}
    if len(records) != len(expected) or {r["name"] for r in records} != expected:
        raise ValueError("Missing or duplicate archived window")
    series = {symbol: {} for symbol in SYMBOL_SPEC}
    for record in records:
        path = directory / record["name"]
        with path.open("rb") as stream:
            if file_digest(stream, "sha256").hexdigest() != record["sha256"]:
                raise ValueError("Archived window checksum mismatch: " + path.name)
        symbol, start, end = path.stem.split("_")
        series[symbol].update(window_observations(path, symbol, start, end, expiries[symbol]))
    return {"schema": SCHEMA, "series": {s: sorted(rows.items()) for s, rows in series.items()}}


def load_chart_seed(raw, checksum):
    if sha256(raw).hexdigest() != checksum:
        raise ValueError('Dhan chart aggregate checksum mismatch')
    obj = json.loads(raw)
    if obj['schema'] != SCHEMA or set(obj['series']) != set(SYMBOL_SPEC):
        raise ValueError('Unknown Dhan chart aggregate')
    for rows in obj['series'].values():
        previous = ''
        if not rows:
            raise ValueError('Empty Dhan chart series')
        for day, iv in rows:
            if not SEED_FIRST <= day <= SEED_END or day <= previous or not _anchor(day) or not positive(iv):
                raise ValueError('Invalid Dhan chart observation')
            previous = day
    return obj['series']


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('archives', type=Path)
    parser.add_argument('inventory', type=Path)
    parser.add_argument('output', type=Path)
    args = parser.parse_args()
    payload = export(args.archives, json.loads(args.inventory.read_bytes()))
    raw = json.dumps(payload, separators=(',', ':'), allow_nan=False).encode()
    digest = sha256(raw).hexdigest()
    for symbol, rows in load_chart_seed(raw, digest).items():
        print(symbol, len(rows), rows[0][0], rows[-1][0])
    args.output.write_bytes(raw)
    print('SHA-256', digest)
