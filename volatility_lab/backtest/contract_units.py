"""Resolve contract units from a capture catalogue or a dated exchange master."""
from datetime import date
from functools import lru_cache
import json
from pathlib import Path


def positive_units(value):
    try:
        units = int(value)
        if isinstance(value, bool) or units <= 0 or float(value) != units:
            return None
        return units
    except (TypeError, ValueError, OverflowError):
        return None


@lru_cache
def _masters():
    data = Path(__file__).resolve().parents[1] / "data" / "option-lot-masters.json"
    return sorted(json.loads(data.read_bytes()), key=lambda m: m["day"], reverse=True)


def contract_units(symbol, expiry, day, catalogue=None):
    """Use only information available on the entry day, keyed by exact expiry."""
    day, expiry = str(day)[:10], str(expiry)[:10]
    try:
        date.fromisoformat(day)
        date.fromisoformat(expiry)
    except ValueError:
        return None, None
    if expiry < day:
        return None, None
    if catalogue:
        scope = catalogue.get("indices", {}).get(symbol, {})
        if isinstance(scope, dict) and "contracts" in scope:
            if catalogue.get("day") != day:
                return None, None
            entry = scope["contracts"].get(expiry) if isinstance(scope["contracts"], dict) else None
            units = positive_units(entry.get("lot_size")) if isinstance(entry, dict) else None
            return (units, "Upstox contract catalogue " + day) if units else (None, None)
        if isinstance(scope, dict) and "option_lot_sizes" in scope:
            if catalogue.get("day") != day:
                return None, None
            sizes = scope["option_lot_sizes"]
            units = positive_units(sizes.get(expiry)) if isinstance(sizes, dict) else None
            return (units, "Upstox contract catalogue " + day) if units else (None, None)
    for master in _masters():
        if master["day"] <= day:
            units = master["contracts"].get(symbol, {}).get(expiry)
            return (units, master["url"]) if units else (None, None)
    return None, None


def unambiguous_day_units(symbol, day):
    """Compatibility for fee calls without an expiry, only when all listed expiries agree."""
    for master in _masters():
        if master["day"] <= day:
            sizes = {size for expiry, size in master["contracts"].get(symbol, {}).items() if expiry >= day}
            return sizes.pop() if len(sizes) == 1 else None
    return None


def recorded_units(position):
    if "lot_size" in position:
        return positive_units(position["lot_size"])
    # Older positions have no size field. Reconcile against their entry-day contract.
    return contract_units(position["sym"], position["exp"], position.get("date") or
                          position.get("session_date") or position.get("triggerTime"))[0]
