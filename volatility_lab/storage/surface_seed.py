"""Portable checksum-pinned daily IV aggregates shared by research and publication."""

from datetime import date, datetime, time, timedelta
from hashlib import sha256
import json
import math
from pathlib import Path
import re

from volatility_lab.core.market_calendar import IST
from volatility_lab.storage.unified_history import SEED_END, SEED_FIRST, SYMBOL_SPEC

CYCLES = {symbol: spec[0] for symbol, spec in SYMBOL_SPEC.items()}
METRICS = (
    "atm_iv_pct",
    "next_iv_pct",
    "term_slope_pp",
    *(f"{metric}_{k}_pp" for k in (2, 3, 5) for metric in ("skew", "butterfly")),
)
SEED_SCHEMA = "dhan-calibrated-1515-v1"
EXPIRY_EVIDENCE = {"calendar_and_traded_candles", "dated_catalogue_and_changing_open_interest"}


def seed_row(symbol, row):
    """The portable seed contains only calibrated daily aggregates from the frozen period."""
    day = date.fromisoformat(row["date"])
    minute = datetime.combine(day, time(15, 15), IST)
    available = datetime.fromisoformat(row["available_at"])
    expiry, expiry_source = row.get("expiry"), row.get("expiry_source")
    if (
        row["source"] != "dhan_historical"
        or row.get("symbol") != symbol
        or row["cycle"] != CYCLES[symbol]
        or not SEED_FIRST <= day.isoformat() <= SEED_END
        or row["minute"] != int(minute.timestamp())
        or available.tzinfo is None
        or available < minute + timedelta(minutes=1)
        or not re.fullmatch("[0-9a-f]{64}", row["calibration_id"])
    ):
        raise ValueError("Invalid calibrated seed observation")
    if expiry is not None:
        expiry_day = date.fromisoformat(expiry)
        next_day = datetime.combine(day + timedelta(days=1), time.min, IST)
        if (
            expiry != expiry_day.isoformat()
            or expiry_day < day
            or expiry_source not in EXPIRY_EVIDENCE
            or available < next_day
        ):
            raise ValueError("Invalid dated expiry evidence in frozen seed")
    elif expiry_source is not None:
        raise ValueError("Unexpected expiry evidence for unresolved rolling series")
    out = dict(
        symbol=symbol,
        date=day.isoformat(),
        minute=row["minute"],
        available_at=available.isoformat(),
        source=row["source"],
        calibration_id=row["calibration_id"],
        expiry=expiry,
        expiry_source=expiry_source,
        cycle=CYCLES[symbol],
    )
    for key in METRICS:
        value = row.get(key)
        if value is not None and (
            type(value) not in (float, int) or not math.isfinite(value) or (key.endswith("_pct") and value <= 0)
        ):
            raise ValueError(f"Invalid daily surface metric {key}")
        out[key] = value
    if out["atm_iv_pct"] is None:
        raise ValueError("Missing calibrated front ATM IV")
    return out


def load_seed(path, checksum):
    data = Path(path).read_bytes()
    if not isinstance(checksum, str) or sha256(data).hexdigest() != checksum:
        raise ValueError("Frozen aggregate seed checksum mismatch")
    seed = json.loads(data)
    if seed.get("schema") != SEED_SCHEMA or set(seed["rows"]) != set(CYCLES):
        raise ValueError("Unknown historical surface seed")
    result = {}
    for symbol in CYCLES:
        rows = [seed_row(symbol, r) for r in seed["rows"][symbol]]
        if len({r["date"] for r in rows}) != len(rows) or len({r["calibration_id"] for r in rows}) > 1:
            raise ValueError("Conflicting dates or calibrations in the aggregate seed")
        result[symbol] = rows
    return result
