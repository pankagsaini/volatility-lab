"""Trading days and session times for NSE index derivatives.

Scheduled publication incorporates verified NSE and BSE annual holiday schedules.
"""
from datetime import date, datetime, time, timedelta
from zoneinfo import ZoneInfo
import hashlib
import json
import os
from pathlib import Path

from volatility_lab.core.annual_calendar import BASE_YEAR, dated_windows, validate_calendar, validate_year
from volatility_lab.core.derivatives_holidays import ISSUED, calendar_2027

MIN_SUPPORTED_YEAR = 2023
_annual_path = os.environ.get('VL_EXCHANGE_CALENDAR')
_calendar = (json.loads(Path(_annual_path).read_bytes()) if _annual_path
             else {'schema': 1, 'years': {'2027': calendar_2027()}})
_annual = validate_calendar(_calendar)
_dated = dated_windows(_calendar)
LAST_SOURCED_HOLIDAY_YEAR = BASE_YEAR + len(_annual)
MAX_SUPPORTED_YEAR = max(2028, LAST_SOURCED_HOLIDAY_YEAR)
CALENDAR_REVISION = hashlib.sha256(json.dumps([_annual, _dated], sort_keys=True).encode()).hexdigest()[:16]


class CalendarHorizonError(ValueError):
    """Raised when a date query falls outside the configured NSE holiday calendar horizon."""
    pass


HOLIDAYS = {
    # 2023 NSE Holidays
    date(2023, 1, 26), date(2023, 3, 7), date(2023, 3, 30), date(2023, 4, 4),
    date(2023, 4, 7), date(2023, 4, 14), date(2023, 5, 1), date(2023, 6, 29),
    date(2023, 8, 15), date(2023, 9, 19), date(2023, 10, 2), date(2023, 10, 24),
    date(2023, 11, 14), date(2023, 11, 27), date(2023, 12, 25),
    # 2024 NSE Holidays
    date(2024, 1, 22), date(2024, 1, 26), date(2024, 3, 8), date(2024, 3, 25),
    date(2024, 3, 29), date(2024, 4, 11), date(2024, 4, 17), date(2024, 5, 1),
    date(2024, 5, 20), date(2024, 6, 17), date(2024, 7, 17), date(2024, 8, 15),
    date(2024, 10, 2), date(2024, 11, 1), date(2024, 11, 15), date(2024, 11, 20), date(2024, 12, 25),
    # 2025 NSE Holidays
    date(2025, 2, 26), date(2025, 3, 14), date(2025, 3, 31), date(2025, 4, 10),
    date(2025, 4, 14), date(2025, 4, 18), date(2025, 5, 1), date(2025, 8, 15),
    date(2025, 8, 27), date(2025, 10, 2), date(2025, 10, 21), date(2025, 10, 22),
    date(2025, 11, 5), date(2025, 12, 25),
    # 2026 NSE Holidays (Verified per NSE Circular FAOP71777)
    date(2026, 1, 15), date(2026, 1, 26), date(2026, 3, 3), date(2026, 3, 26),
    date(2026, 3, 31), date(2026, 4, 3), date(2026, 4, 14), date(2026, 5, 1),
    date(2026, 5, 28), date(2026, 6, 26), date(2026, 9, 14), date(2026, 10, 2),
    date(2026, 10, 20), date(2026, 11, 10), date(2026, 11, 24), date(2026, 12, 25),
    # 2028 provisional weekday holidays, awaiting the annual NSE circular
    date(2028, 1, 26), date(2028, 2, 23), date(2028, 3, 13), date(2028, 3, 27),
    date(2028, 4, 4), date(2028, 4, 7), date(2028, 4, 14), date(2028, 5, 1),
    date(2028, 5, 5), date(2028, 8, 15), date(2028, 8, 23), date(2028, 9, 27),
    date(2028, 10, 2), date(2028, 10, 17), date(2028, 10, 18), date(2028, 11, 2),
    date(2028, 12, 25),
}

# Exchange-declared additional sessions, including Muhurat, budget and split trading days.
SPECIAL_SESSIONS = {
    date(2023, 11, 12),
    date(2024, 1, 20),
    # NSE/MSD/60677 and NSE/MSD/61893. Split sessions count once for daily returns.
    date(2024, 3, 2), date(2024, 5, 18),
    date(2024, 11, 1),
    date(2025, 2, 1),
    date(2025, 10, 21),
    date(2026, 2, 1),
    date(2026, 11, 8),
    date(2027, 10, 29),
    date(2028, 10, 17),
}

for _year, _record in _annual.items():
    _closed, _special = validate_year(int(_year), _record)
    HOLIDAYS = {d for d in HOLIDAYS if d.year != int(_year)} | set(_closed)
    SPECIAL_SESSIONS = {d for d in SPECIAL_SESSIONS if d.year != int(_year)} | {_special}

IST = ZoneInfo('Asia/Kolkata')
# Exchange continuous-session windows, excluding pre-open and trade modification.
# NSE/FAOP/70320, NSE/CMTR/72349 and NSE/FAOP/76940.
SPECIAL_SESSION_TIMES = {
    # NSE/FAOP/59126 and NSE/FAOP/64630.
    date(2023, 11, 12): (time(18, 15), time(19, 15)),
    date(2024, 11, 1): (time(18), time(19)),
    # Full Saturday sessions per NSE/MSD/60340 and NSE/FAOP/65730.
    date(2024, 1, 20): (time(9, 15), time(15, 30)),
    date(2025, 2, 1): (time(9, 15), time(15, 30)),
    date(2025, 10, 21): (time(13, 45), time(14, 45)),
    date(2026, 2, 1): (time(9, 15), time(15, 30)),
    date(2026, 11, 8): (time(14, 20), time(15, 40)),
}

SPLIT_SESSIONS = {
    date(2024, 3, 2): ((time(9, 15), time(10)), (time(11, 30), time(12, 30))),
    date(2024, 5, 18): ((time(9, 15), time(10)), (time(11, 30), time(12, 30))),
}


def session_window(d):
    """Return the day's open and final close, or the interval for a supplied timestamp.

    During an officially scheduled break a timestamp has no trading window.
    A daily observation always spans the first open to the final close.
    """
    if isinstance(d, datetime):
        if d.tzinfo is None:
            raise ValueError('A session timestamp must specify its timezone.')
        d = d.astimezone(IST)
    cur = _coerce_date(d)
    if cur.isoformat() in _dated:
        hours = _dated[cur.isoformat()]
        if len(hours) == 4:
            if isinstance(d, datetime):
                minute = d.hour * 60 + d.minute
                if hours[1] <= minute < hours[2]:
                    return None
                hours = hours[:2] if minute < hours[1] else hours[2:]
            else:
                hours = (hours[0], hours[-1])
        return tuple(datetime.combine(cur, time(m // 60, m % 60), tzinfo=IST) for m in hours) if hours else None
    if not is_trading_day(cur, include_special=True):
        return None
    if cur in SPLIT_SESSIONS:
        first, last = SPLIT_SESSIONS[cur]
        if isinstance(d, datetime):
            if first[1] <= d.time() < last[0]:
                return None
            times = first if d.time() < first[1] else last
        else:
            times = (first[0], last[1])
    elif cur in SPECIAL_SESSIONS:
        times = SPECIAL_SESSION_TIMES.get(cur)
        if times is None:
            return None
    else:
        # NSE/FAOP/75472 (CAS go-live) and NSE/FAOP/77356 (CAS revision).
        closing = time(15, 30) if cur < date(2026, 8, 3) else (
            time(15, 40) if cur < date(2026, 12, 7) else time(15, 45))
        times = (time(9, 15), closing)
    return tuple(datetime.combine(cur, t, tzinfo=IST) for t in times)


def expiry_close(d):
    """Sourced close for expiring NSE index derivatives (ACT/365 valuation)."""
    cur = _coerce_date(d)
    window = session_window(cur)
    if window is None:
        raise ValueError(f'No verified expiry session timing for {cur}.')
    # From 7 Dec 2026 expiring index contracts cease at 15:30, while other
    # index derivatives continue to 15:45 (NSE/FAOP/77356).
    if cur >= date(2026, 12, 7) and window[0].time() == time(9, 15):
        return min(window[1], datetime.combine(cur, time(15, 30), tzinfo=IST))
    return window[1]


def _coerce_date(value) -> date:
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    return date.fromisoformat(str(value)[:10])


def sourced_year_at(day):
    """Keep the 2027 circulars out of decisions predating their publication.

    Neither circular supplies an intraday release timestamp. Use the first
    subsequent IST date as the earliest unambiguous availability.
    """
    if _coerce_date(day) <= ISSUED:
        return min(BASE_YEAR, LAST_SOURCED_HOLIDAY_YEAR)
    return LAST_SOURCED_HOLIDAY_YEAR


def require_sourced(d):
    cur = _coerce_date(d)
    if cur.year > LAST_SOURCED_HOLIDAY_YEAR and cur.isoformat() not in _dated:
        raise CalendarHorizonError(f"Provisional NSE calendar for {cur}; last sourced year is {LAST_SOURCED_HOLIDAY_YEAR}.")


def is_trading_day(d, include_special: bool = False, *, allow_provisional=False) -> bool:
    cur = _coerce_date(d)
    if cur.isoformat() in _dated:
        return bool(_dated[cur.isoformat()]) and (include_special or (cur.weekday() < 5 and cur not in HOLIDAYS))
    if cur.year < MIN_SUPPORTED_YEAR or cur.year > MAX_SUPPORTED_YEAR:
        raise CalendarHorizonError(f"Date {cur} falls outside configured NSE holiday calendar horizon ({MIN_SUPPORTED_YEAR}-{MAX_SUPPORTED_YEAR}).")
    if not allow_provisional:
        require_sourced(cur)
    if include_special and cur in SPECIAL_SESSIONS:
        return True
    return cur.weekday() < 5 and cur not in HOLIDAYS


def last_trading_day_on_or_before(d, include_special: bool = False, *, allow_provisional=False) -> date:
    cur = _coerce_date(d)
    if cur.year < MIN_SUPPORTED_YEAR or cur.year > MAX_SUPPORTED_YEAR:
        raise CalendarHorizonError(f"Date {cur} falls outside configured NSE holiday calendar horizon ({MIN_SUPPORTED_YEAR}-{MAX_SUPPORTED_YEAR}).")
    while not is_trading_day(cur, include_special=include_special, allow_provisional=allow_provisional):
        cur -= timedelta(days=1)
    return cur


def check_horizon_warning(as_of_date: date | datetime | None = None) -> str | None:
    """Return a warning string if current date is within 365 days of calendar horizon expiration."""
    ref_d = (
        as_of_date.date() if isinstance(as_of_date, datetime) else (as_of_date or date.today())
    )
    horizon_end = date(LAST_SOURCED_HOLIDAY_YEAR, 12, 31)
    days_left = (horizon_end - ref_d).days
    if days_left <= 0:
        return f"CRITICAL: NSE calendar horizon expired on {horizon_end}. Update market_calendar.py immediately."
    if days_left <= 365:
        return f"WARNING: NSE calendar horizon expires in {days_left} days ({horizon_end}). Update per annual protocol."
    return None


def research_session(at):
    """Session whose expiry belongs on the dedicated desk at this instant."""
    if at.tzinfo is None:
        raise ValueError('Expiry selection requires a timestamp with timezone.')
    local = at.astimezone(IST)
    day = local.date()
    window = session_window(day)
    if window and local < window[1]:
        return day
    day += timedelta(days=1)
    while not is_trading_day(day, include_special=True):
        day += timedelta(days=1)
    return day


def completed_session(now):
    if now.tzinfo is None:
        raise ValueError('Refresh requires a timezone-aware timestamp.')
    now = now.astimezone(IST)
    # Publication can still serve the last confirmed session across a year rollover.
    # Expiry clocks and new forecasts keep their strict sourced-horizon checks.
    last_sourced_day = date(LAST_SOURCED_HOLIDAY_YEAR, 12, 31)
    last_dated = max((date.fromisoformat(d) for d in _dated), default=last_sourced_day)
    search_from = min(now.date(), max(last_sourced_day, last_dated))
    for offset in range(30):
        day = search_from - timedelta(days=offset)
        if day.year > LAST_SOURCED_HOLIDAY_YEAR and day.isoformat() not in _dated:
            continue
        window = session_window(day)
        if window:
            available = max(window[1] + timedelta(minutes=30), datetime.combine(day, time(16, 30), IST))
            if now >= available:
                return day
    raise ValueError('No completed exchange session found.')
