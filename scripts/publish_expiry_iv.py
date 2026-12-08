"""Publish expiry-day rolling ATM IV from captured Upstox chains, including minutes before a visitor arrived."""
import argparse
from datetime import datetime
import json
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from scripts.replay_capture_source import fetch_captures, session_sources  # noqa: E402
from volatility_lab.core.market_calendar import IST  # noqa: E402


def save(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_suffix(".tmp")
    temp.write_text(json.dumps(value, allow_nan=False, separators=(",", ":")), encoding="utf-8")
    temp.replace(path)


def publish(group, reader, day, cache, output):
    files = reader.inventory(day, day).get(day, [])
    if group == "primary":
        files = [f for f in files if f["name"].endswith("_complete.json.gz")]
    if not files:
        print(group, day, "no captures yet")
        return
    checkpoint = cache / f"{day}-{group}.json"
    saved = json.loads(checkpoint.read_bytes()) if checkpoint.exists() else {}
    known = {f["name"]: saved[f["name"]] for f in files
             if f["name"] in saved and saved[f["name"]]["digest"] == f["md5Checksum"]}

    def scan(batch):
        pending = [f for f in batch if f["name"] not in known]
        if not pending:
            return
        with TemporaryDirectory() as raw:
            paths = fetch_captures(reader, day, raw, pending)
            result = subprocess.run(["node", str(ROOT / "scripts/expiry_iv_captures.cjs"), day, group],
                                    input=json.dumps([str(p) for p in paths]), text=True,
                                    stdout=subprocess.PIPE, check=True)
        extracted = json.loads(result.stdout)
        for f in pending:
            known[f["name"]] = dict(extracted[f["name"]], digest=f["md5Checksum"])

    # A dated listing on both ends avoids downloading thousands of non-expiry chains.
    for f in (files[0], files[-1]):
        scan([f])
    points = {}
    if not (known[files[0]["name"]]["outsideExpiry"] and known[files[-1]["name"]]["outsideExpiry"]
            and not any(r["points"] for r in known.values())):
        for i in range(0, len(files), 36):
            scan(files[i:i+36])
        for row in known.values():
            for sym, point in row["points"].items():
                minute = point[0] // 60000
                series = points.setdefault(sym, {})
                if minute not in series or point[0] > series[minute][0]:
                    series[minute] = point
    save(checkpoint, known)
    series = {sym: [rows[m] for m in sorted(rows)] for sym, rows in points.items()}
    save(output / f"{day}-{group}.json", {"schema": 1, "day": day, "series": series})
    print(day, group, {sym: len(rows) for sym, rows in series.items()}, flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--cache", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    day = datetime.now(IST).date().isoformat()
    failures = []
    for group in ("primary", "secondary"):
        try:
            with session_sources([group]) as readers:
                publish(group, readers[group], day, args.cache, args.output)
        except Exception as exc:
            failures.append(f"{group}: {type(exc).__name__}: {exc}")
    if failures:
        raise SystemExit("\n".join(failures))
