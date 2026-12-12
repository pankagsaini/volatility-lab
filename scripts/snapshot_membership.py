"""Match the desk's active expiry membership and receipt clock for one symbol."""
from datetime import date, datetime, timedelta
from math import isfinite

from volatility_lab.core.market_calendar import IST, expiry_close


UNDERLYINGS = {
    "NIFTY": "NSE_INDEX|Nifty 50", "BANKNIFTY": "NSE_INDEX|Nifty Bank",
    "SENSEX": "BSE_INDEX|SENSEX", "FINNIFTY": "NSE_INDEX|Nifty Fin Service",
    "MIDCPNIFTY": "NSE_INDEX|NIFTY MID SELECT",
}


def _primary_cutoff(report, day):
    # A same-day verified NFO window can precede release of the annual calendar.
    dated = report.get("nfo_window") or {}
    if dated.get("day") != day:
        return expiry_close(day)
    start, end = dated["startMins"], dated["endMins"]
    if type(start) is not int or type(end) is not int or not 0 <= start < end < 1440:
        raise ValueError("Invalid dated exchange session")
    if start == 555 and day >= "2026-12-07":
        end = min(end, 930)
    return datetime.fromisoformat(day).replace(tzinfo=IST) + timedelta(minutes=end)


def active_chain_times(report, symbol, stamp, *, allow_option_only=False):
    """Return one validated observation time per required expiry, or reject the group."""
    stamp = stamp.astimezone(IST)
    day = stamp.date().isoformat()
    primary = symbol in ("NIFTY", "BANKNIFTY")
    catalogue = report["catalogue"]
    if report["day"] != day or catalogue.get("day") != day:
        raise ValueError("Mismatched catalogue day")
    source = report
    scope = catalogue["indices"].get(symbol)
    if scope is None and allow_option_only and not primary:
        source = report["option_only"]
        scope = source["indices"][symbol]
    if not isinstance(scope, dict):
        raise ValueError(f"Missing {symbol} catalogue")
    listed = scope.get("option_expiries")
    if (not isinstance(listed, list) or not listed or listed != sorted(set(listed))
            or any(date.fromisoformat(e).isoformat() != e or e < day for e in listed)):
        raise ValueError(f"Invalid {symbol} expiry list")
    expected = set(listed)
    if primary and day in expected and stamp >= _primary_cutoff(report, day):
        expected.remove(day)
    seen, observed = set(), {}
    for rec in source["records"]:
        name, _, expiry = rec["label"].partition("|")
        if name != symbol:
            continue
        if expiry in seen or expiry not in listed or not isinstance(rec["data"], list) or not rec["data"]:
            raise ValueError(f"Invalid or duplicate {symbol} chain")
        seen.add(expiry)
        received = datetime.fromisoformat(rec["retrieved_at"])
        chain = datetime.fromisoformat(rec.get("chain_retrieved_at", rec["retrieved_at"]) if primary
                                       else rec["chain_retrieved_at"])
        if (not chain.tzinfo or not received.tzinfo or chain.astimezone(IST).date() != stamp.date()
                or not stamp - timedelta(minutes=2) <= chain <= received <= stamp):
            raise ValueError(f"Invalid {symbol} chain time outside the capture window")
        strikes = set()
        for row in rec["data"]:
            strike = row["strike_price"]
            if (row["underlying_key"] != UNDERLYINGS[symbol] or row["expiry"] != expiry
                    or type(strike) not in (float, int) or not isfinite(strike) or strike <= 0 or strike in strikes):
                raise ValueError(f"Invalid {symbol} strike or contract identity")
            if source is report:
                spot = row.get("underlying_spot_price")
                if type(spot) not in (float, int) or not isfinite(spot) or spot <= 0:
                    raise ValueError(f"Invalid {symbol} underlying spot")
            strikes.add(strike)
        if expiry in expected:
            observed[expiry] = chain.astimezone(IST)
    if primary and not observed:
        raise ValueError("Snapshot requires active option chains for both indices")
    if not expected or observed.keys() != expected:
        raise ValueError(f"Incomplete {symbol} expiry membership")
    return observed
