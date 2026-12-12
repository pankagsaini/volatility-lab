"""Match the desk's active expiry membership and receipt clock for one symbol."""
from datetime import date, datetime, timedelta
from math import isfinite

from volatility_lab.core.market_calendar import IST, expiry_close


UNDERLYINGS = {
    "NIFTY": "NSE_INDEX|Nifty 50", "BANKNIFTY": "NSE_INDEX|Nifty Bank",
    "SENSEX": "BSE_INDEX|SENSEX", "FINNIFTY": "NSE_INDEX|Nifty Fin Service",
    "MIDCPNIFTY": "NSE_INDEX|NIFTY MID SELECT",
}


def session_periods(window, day, *, primary):
    """Check disjoint trading periods and their enclosing full-day bounds."""
    start_key, end_key = ("startMins", "endMins") if primary else ("start", "end")
    midnight = datetime.fromisoformat(day).replace(tzinfo=IST)
    base = 0 if primary else int(midnight.timestamp()*1000)
    unit = 1 if primary else 60000
    if not isinstance(window, dict) or type(window.get(start_key)) is not int or type(window.get(end_key)) is not int:
        raise ValueError("Invalid exchange bounds")
    rows = window.get("windows", [window])
    if not isinstance(rows, list) or not rows:
        raise ValueError("Missing exchange periods")
    periods = []
    for row in rows:
        if not isinstance(row, dict):
            raise ValueError("Invalid dated exchange session")
        start, end = row.get(start_key), row.get(end_key)
        if (type(start) is not int or type(end) is not int or not base <= start < end < base + unit*1440
                or start % unit or end % unit or (periods and start <= periods[-1][1])):
            raise ValueError("Invalid dated exchange session")
        periods.append((start, end))
    if window.get(start_key) != periods[0][0] or window.get(end_key) != periods[-1][1]:
        raise ValueError("Exchange periods disagree with full session")
    return periods


def public_nfo_window(window, day):
    if not isinstance(window, dict) or window.get("day") != day:
        raise ValueError("Mismatched dated NFO session")
    periods = session_periods(window, day, primary=True)
    result = {"day":day, "startMins":periods[0][0], "endMins":periods[-1][1]}
    if "windows" in window:
        result["windows"] = [{"startMins":start, "endMins":end} for start, end in periods]
    return result


def dated_nfo_period(report, stamp):
    stamp = stamp.astimezone(IST)
    day = stamp.date().isoformat()
    window = report["nfo_window"]
    if not isinstance(window, dict) or window.get("day") != day:
        raise ValueError("Mismatched dated NFO session")
    midnight = datetime.fromisoformat(day).replace(tzinfo=IST)
    minute = (stamp-midnight).total_seconds()/60
    for start, end in session_periods(window, day, primary=True):
        if start <= minute < end + 1:
            return midnight + timedelta(minutes=start), midnight + timedelta(minutes=end)
    raise ValueError("Snapshot outside dated trading periods")


def _primary_cutoff(report, day):
    # A same-day verified NFO window can precede release of the annual calendar.
    if report.get("nfo_window") is None:
        return expiry_close(day)
    dated = public_nfo_window(report["nfo_window"], day)
    start, end = dated["startMins"], dated["endMins"]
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
    period_start = None
    if primary and report.get("nfo_window") is not None:
        period_start, _ = dated_nfo_period(report, stamp)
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
                or (period_start and chain < period_start)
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
