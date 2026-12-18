"""Generate a date-first GitHub index without moving or rewriting baseline evidence."""

import argparse
import hashlib
import json
from collections import Counter
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
ARCHIVE = ROOT / "archive"
SYMBOLS = ("NIFTY", "BANKNIFTY", "SENSEX", "FINNIFTY", "MIDCPNIFTY")


def index(replay):
    manifest = json.loads((replay / "manifest.json").read_text(encoding="utf-8"))
    records = {}
    files = set()
    totals = Counter()
    for item in manifest["sessions"]:
        symbol, day = item["symbol"], item["date"]
        if symbol not in SYMBOLS or date.fromisoformat(day).isoformat() != day:
            raise ValueError("Invalid index or date")
        key = (day, symbol)
        filename = f"{symbol}-{day}.json"
        if key in records or item["file"] != filename:
            raise ValueError(f"Duplicate or mislabelled session {filename}")
        raw = (replay / filename).read_bytes().replace(b"\r\n", b"\n")
        if hashlib.sha256(raw).hexdigest() != item["sha256"]:
            raise ValueError(f"Hash mismatch in {filename}")
        records[key] = filename
        files.add(filename)
        totals[symbol] += 1
    actual = {p.name for p in replay.glob("*.json")} - {"manifest.json"}
    if not records or files != actual:
        raise ValueError(f"Manifest and archive differ {sorted(files ^ actual)}")
    days = sorted({key[0] for key in records}, reverse=True)
    lines = [
        "# Recorded sessions by date",
        "",
        f"**{len(records):,} index files** across **{len(days):,} dates** from {days[-1]} through {days[0]}.",
        "",
        "Select an index to inspect its baseline file. A dash means the baseline has no file for that index and date. "
        "A link confirms a matching file digest. Check the [manifest](backtest/replay/manifest.json) for coverage and exclusions.",
        "",
        "[Data catalog](README.md) · [Subsequent import receipts](https://github.com/pankagsaini/volatility-lab/tree/backtest-session-data)",
        "",
        "| Index | " + " | ".join(SYMBOLS) + " |",
        "| --- |" + " ---: |" * len(SYMBOLS),
        "| Files | " + " | ".join(str(totals[s]) for s in SYMBOLS) + " |",
        "",
    ]
    months = sorted({day[:7] for day in days}, reverse=True)
    lines.append(" · ".join(f"[{m}](#{m})" for m in months))
    for month in months:
        lines.extend(["", f"## {month}", "", "| Date | " + " | ".join(SYMBOLS) + " |",
                      "| --- |" + " --- |" * len(SYMBOLS)])
        for day in days:
            if day[:7] != month:
                continue
            cells = [f"[{s}](backtest/replay/{records[day, s]})" if (day, s) in records else "—" for s in SYMBOLS]
            lines.append(f"| {day} | " + " | ".join(cells) + " |")
    return "\n".join(lines) + "\n"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--write", action="store_true", help="Refresh only the human-readable session index")
    args = parser.parse_args()
    text = index(ARCHIVE / "backtest/replay")
    target = ARCHIVE / "sessions.md"
    if args.write:
        target.write_bytes(text.encode("utf-8"))
    elif not target.exists() or target.read_text(encoding="utf-8") != text:
        raise SystemExit("Refresh the session index with python scripts/session_index.py --write")
    print(text.splitlines()[2])


if __name__ == "__main__":
    main()
