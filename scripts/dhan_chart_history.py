"""Offline daily chart observations in Dhan's native IV units (percent)."""
import argparse
from datetime import date, datetime
from hashlib import file_digest, sha256
import json
from pathlib import Path
import sys
import zipfile

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from volatility_lab.storage.unified_history import IST, SEED_FIRST, SEED_END, SYMBOL_SPEC, _anchor, _center, positive

SCHEMA = 'dhan-native-front-atm-1515-v1'


def paired_iv(call, put, step):
    if not call or not put:
        return None
    strike, spot, iv = call
    put_strike, put_spot, put_iv = put
    if (not all(positive(x) for x in (*call, *put)) or strike != put_strike
            or strike != _center(spot, step) or strike != _center(put_spot, step)):
        return None
    return (iv + put_iv) / 2


def window_observations(path, symbol, start, end):
    from scripts import dhan_options_downloader as dhan

    cycle, step, _ = SYMBOL_SPEC[symbol]
    call, put = (f"{cycle}_1_ATM_{side}" for side in ("CALL", "PUT"))
    legs = {}
    with zipfile.ZipFile(path) as archive:
        manifest = json.loads(archive.read("manifest.json"))
        requests = dhan.series(symbol, date.fromisoformat(start), date.fromisoformat(end), False)
        for key, endpoint, request in requests:
            if key not in {"spot", call, put}:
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
                if minute % 86400 != 9 * 3600 + 45 * 60:  # 15:15 IST
                    continue
                stamp = datetime.fromtimestamp(minute, IST)
                day = stamp.date().isoformat()
                if start <= day < end and stamp == _anchor(day):
                    observations[day] = True if key == "spot" else tuple(data[k][i] for k in ("strike", "spot", "iv"))
            legs[key] = observations

    for day in legs["spot"]:
        value = paired_iv(legs[call].get(day), legs[put].get(day), step)
        if value is not None:
            yield day, round(value, 6)


def export(directory, inventory):
    from scripts import dhan_options_downloader as dhan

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
        series[symbol].update(window_observations(path, symbol, start, end))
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
