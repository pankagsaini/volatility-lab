"""Build the pilot's dated closing-risk series from the existing historical Drive mirror."""
import argparse
from datetime import date, datetime, timedelta
import gzip
from hashlib import sha256
import json
import math
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from volatility_lab.ingestion.snapshot_risk import closing_risk_series

KEYS = {"SENSEX": "BSE_INDEX|SENSEX", "FINNIFTY": "NSE_INDEX|Nifty Fin Service",
        "MIDCPNIFTY": "NSE_INDEX|NIFTY MID SELECT"}


def build(archive):
    manifest = json.loads((archive / "coverage.json").read_bytes())
    result = {}
    available = {}
    for symbol, key in KEYS.items():
        entry, = (f for f in manifest["files"] if f["symbol"] == symbol and f["unit"] == "days")
        path = (archive / entry["file"].replace("\\", "/")).resolve()
        if not path.is_relative_to(archive.resolve()):
            raise ValueError("Invalid candle archive path")
        raw = path.read_bytes()
        if sha256(raw).hexdigest() != entry["sha256"]:
            raise ValueError(f"{symbol} candle archive checksum mismatch")
        bundle = json.loads(gzip.decompress(raw))
        if (bundle["provider"], bundle["instrument_key"], bundle["unit"], bundle["interval"]) != ("Upstox", key, "days", 1):
            raise ValueError(f"Unexpected candle source for {symbol}")
        recorded = datetime.fromisoformat(bundle["captured_at"])
        available[symbol] = recorded.isoformat()
        # Always exclude the capture date unless the regular exchanges have both closed.
        through = recorded.date() - timedelta(days=int((recorded.hour, recorded.minute) < (16, 0)))
        candles = sorted((r[0][:10], r[4]) for r in bundle["candles"])
        days = [day for day, _ in candles]
        closes = [close for _, close in candles]
        if len(set(days)) != len(candles) or len(candles) != entry["rows"] or not all(math.isfinite(c) and c > 0 for c in closes):
            raise ValueError(f"Invalid daily records for {symbol}")
        start = max(date(2025, 1, 1), through - timedelta(days=730))
        result[symbol] = [[day, risk["close"], *(round(risk[k], 4) for k in ("hv10", "hv20", "hv30", "ewma"))]
                          for day, risk in closing_risk_series(days, closes, start.isoformat(), through.isoformat())]
        if not result[symbol]:
            raise ValueError(f"No verified closes for {symbol}")
    return {"schema": 1, "source": "Upstox daily index closes", "available_at": available, "series": result}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("archive", type=Path, help="index-expansion folder on the historical Drive")
    parser.add_argument("--output", type=Path, default=Path("docs/index-pilot-history.json"))
    args = parser.parse_args()
    result = build(args.archive)
    args.output.write_text(json.dumps(result, separators=(",", ":"), allow_nan=False), encoding="utf-8")
