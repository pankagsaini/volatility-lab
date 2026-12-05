"""Extract decision and execution minutes from signed Dhan windows. Private cache."""

from __future__ import annotations
import argparse
from concurrent.futures import ProcessPoolExecutor
import csv
from datetime import date, timedelta
import gzip
import hashlib
import io
import json
from pathlib import Path
import re
import zipfile
import numpy as np

BASE = Path("G:/My Drive/Historical Data/Volatility Lab - Historical Archives")
STAGING = BASE / "Dhan minute history staging"
OPTIONS = STAGING / "history-v1_2021-11-27_2026-11-27"
HOLDOUT = date(2025, 10, 1)
END = date(2026, 11, 28)
CLOCKS = (558, 560, 563, 565, 750, 752, 915)  # IST, bar start
COLS = ("day", "minute", "ordinal", "offset", "side", "strike", "open", "close", "iv", "spot", "volume")


def extract(task):
    source, target, expected, final = task
    blob = source.read_bytes()
    if hashlib.sha256(blob).hexdigest() != expected:
        raise ValueError(f"Source revision mismatch {source.name}")
    symbol = source.name.split("_")[0]
    cycle = "WEEK" if symbol == "NIFTY" else "MONTH"
    start = HOLDOUT if final else date(2021, 11, 27)
    end = END if final else HOLDOUT
    epoch = date(1970, 1, 1)
    count = 0
    temp = target.with_suffix(".tmp")
    with zipfile.ZipFile(io.BytesIO(blob)) as z, gzip.open(temp, "wt", newline="") as out:
        writer = csv.writer(out)
        writer.writerow(COLS)
        for name in z.namelist():
            m = re.fullmatch(cycle + r"_(1|2)_ATM([+-]\d+)?_(CALL|PUT)\.json", name)
            if not m:
                continue
            ordinal = int(m[1])
            offset = int(m[2] or 0)
            side = "CE" if m[3] == "CALL" else "PE"
            obj = json.loads(z.read(name))
            if obj["request"]["expiryCode"] != ordinal or obj["request"]["expiryFlag"] != cycle:
                raise ValueError(name)
            data = obj["response"]["data"].get(side.lower()) or {}
            t = np.asarray(data.get("timestamp", []), dtype="int64") + 19800
            days = t // 86400
            minutes = t // 60 % 1440
            take = np.flatnonzero(
                (days >= (start - epoch).days) & (days < (end - epoch).days) & np.isin(minutes, CLOCKS)
            )
            for i in take:
                writer.writerow(
                    (
                        (epoch + timedelta(days=int(days[i]))).isoformat(),
                        minutes[i],
                        ordinal,
                        offset,
                        side,
                        *(data[k][i] for k in COLS[5:]),
                    )
                )
            count += len(take)
    temp.replace(target)
    return source.name, count


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("out", type=Path)
    parser.add_argument("--holdout", action="store_true")
    args = parser.parse_args()
    args.out.mkdir(parents=True, exist_ok=True)
    summary = json.loads((STAGING / "offline-integrity-summary.json").read_bytes())
    tasks = []
    for p in sorted(OPTIONS.glob("*.zip")):
        _, first, last = p.stem.split("_")
        if (args.holdout and last <= HOLDOUT.isoformat()) or (not args.holdout and first >= HOLDOUT.isoformat()):
            continue
        target = args.out / (p.stem + ".csv.gz")
        tasks.append((p, target, summary[p.name]["sha256"], args.holdout))
    with ProcessPoolExecutor(max_workers=5) as pool:
        for name, n in pool.map(extract, tasks):
            print(name, n, flush=True)


if __name__ == "__main__":
    main()
