"""Offline fixed-clock broker IV analytics. All IV values are annual percentage points.

The front and next ordinals use NIFTY WEEK and BANKNIFTY MONTH. Historical
rows describe the 15:15 IST minute, and must be read after available_at.
"""

from collections import defaultdict
from datetime import date, datetime, time, timedelta
import json
import math
import os
from pathlib import Path
import re

from volatility_lab.storage.iv_calibration import IST, STRIKE_STEP, bounds, fingerprint, read_release

SYMBOL_SPEC = {
    "NIFTY": ("WEEK", STRIKE_STEP["NIFTY"], "NSE_INDEX|Nifty 50"),
    "BANKNIFTY": ("MONTH", STRIKE_STEP["BANKNIFTY"], "NSE_INDEX|Nifty Bank"),
}
# The frozen Dhan seed covers SYMBOL_SPEC. Live captures have their own instrument universe.
LIVE_SPEC = {**SYMBOL_SPEC, "SENSEX": ("WEEK", 100, "BSE_INDEX|SENSEX"),
             "FINNIFTY": ("MONTH", 50, "NSE_INDEX|Nifty Fin Service"),
             "MIDCPNIFTY": ("MONTH", 25, "NSE_INDEX|NIFTY MID SELECT")}
ANCHOR = time(15, 15)
SEED_FIRST, SEED_END = "2021-11-27", "2026-11-26"


def finite(x):
    return isinstance(x, (float, int)) and not isinstance(x, bool) and math.isfinite(x)


def positive(x):
    return finite(x) and x > 0


def stamp(text):
    if not isinstance(text, str):
        raise ValueError("a timestamp with an explicit timezone is required")
    value = datetime.fromisoformat(text)
    if value.utcoffset() is None:
        raise ValueError("missing timezone")
    return value.astimezone(IST)


def _selector(cycle, ordinal, offset, side):
    at = f"ATM{offset:+d}" if offset else "ATM"
    return f"{cycle}_{ordinal}_{at}_{'CALL' if side == 'CE' else 'PUT'}"


def _review(path, symbol):
    if not path:
        return None
    with Path(path).open(encoding="utf-8-sig") as stream:
        doc = json.load(stream)
    report = doc["report"]
    if report.get("schema") != 2 or fingerprint(report) != doc.get("report_sha256"):
        raise ValueError("unsupported or changed calibration report")
    approval = doc.get("approvals", {}).get(symbol)
    if approval is None:
        return None
    releases = report.get("release_db_sha256")
    if (
        not re.fullmatch("[a-f0-9]{64}", report.get("calibration_db_sha256", ""))
        or not isinstance(releases, list)
        or not releases
        or any(not isinstance(sha, str) or not re.fullmatch("[a-f0-9]{64}", sha) for sha in releases)
    ):
        raise ValueError("calibration approval requires exact frozen release checksums")
    stats = report["symbols"][symbol]
    limit = approval.get("max_p95_residual_pp")
    if not (
        finite(limit)
        and limit >= 0
        and positive(report["scale"])
        and finite(report["offset_pp"])
        and stats["sessions"] >= 2
        and stats["sides"] == 2
        and stats["strikes"] >= 2
        and finite(stats["p95_abs_residual_pp"])
        and stats["p95_abs_residual_pp"] <= limit
        and all(
            isinstance(approval.get(key), str) and approval[key].strip()
            for key in ("reviewer", "unit_evidence", "annualization_evidence")
        )
    ):
        raise ValueError("calibration approval lacks verified units, basis or acceptable matched evidence")
    reviewed = stamp(approval["reviewed_at"])
    release = stamp(approval["archive_available_at"])
    # Evidence from a whole session cannot support an earlier intraday decision.
    if reviewed.date() <= date.fromisoformat(stats["last_session"]):
        raise ValueError("review timestamp precedes the end of the evidence period")
    first, last = approval["valid_from"], approval["valid_through"]
    bounds(first, last)
    eligible = {
        name
        for name, cell in stats["selectors"].items()
        if cell["sessions"] >= 2 and finite(cell["p95_abs_residual_pp"]) and cell["p95_abs_residual_pp"] <= limit
    }
    return {
        "id": fingerprint({"report_sha256": doc["report_sha256"], "approval": approval}),
        "reviewed": max(reviewed, release),
        "scale": report["scale"],
        "offset": report["offset_pp"],
        "first": max(SEED_FIRST, first),
        "last": min(SEED_END, last),
        "eligible": eligible,
        "releases": frozenset(releases),
    }


def _center(spot, step):
    if not positive(spot):
        return None
    lower = math.floor(spot / step) * step
    if math.isclose(spot - lower, step / 2, abs_tol=1e-8, rel_tol=0):
        return None
    return lower if spot - lower < step / 2 else lower + step


def _cycle(symbol, cycle):
    if symbol not in SYMBOL_SPEC:
        raise ValueError("unsupported index")
    if cycle is None:
        return SYMBOL_SPEC[symbol][0]
    if cycle == "MONTH" or (cycle == "WEEK" and symbol == "NIFTY"):
        return cycle
    raise ValueError("unsupported expiry cycle")


def _surface(symbol, cycle, day, minute, source, captured_at, legs, expiry, review=None, expiry_source=None):
    """Each leg is (ordinal, returned strike, side, spot, raw IV, Dhan selector or None)."""
    step = LIVE_SPEC[symbol][1]
    sides = defaultdict(set)
    centers = defaultdict(set)
    for ordinal, strike, side, spot, iv, selector in legs:
        center = _center(spot, step)
        if center is None or not positive(strike) or not positive(iv) or side not in ("CE", "PE"):
            continue
        offset = (strike - center) / step
        if not float(offset).is_integer():
            continue
        offset = int(offset)
        if review is not None:
            if selector != _selector(cycle, ordinal, offset, side) or selector not in review["eligible"]:
                continue
            iv = iv * review["scale"] + review["offset"]
            if not positive(iv):
                continue
        centers[ordinal].add(center)
        sides[ordinal, offset, side].add(iv)

    def leg(ordinal, k, side):
        vals = sides[ordinal, k, side]
        return next(iter(vals)) if len(centers[ordinal]) == 1 and len(vals) == 1 else None

    def atm(ordinal):
        c, p = leg(ordinal, 0, "CE"), leg(ordinal, 0, "PE")
        return (p + c) / 2 if c is not None and p is not None else None

    front, nxt = atm(1), atm(2)
    if front is None:
        return None
    row = dict(
        symbol=symbol,
        date=day,
        minute=minute,
        available_at=captured_at.isoformat(),
        cycle=cycle,
        expiry=expiry,
        expiry_source="upstox_dated_catalogue" if source == "upstox_live" else expiry_source,
        source=source,
        calibration_id=review["id"] if review else None,
        atm_iv_pct=front,
        next_iv_pct=nxt,
        far_iv_pct=atm(3),
        term_slope_pp=None if nxt is None else nxt - front,
    )
    for k in (2, 3, 5):
        c, p = leg(1, k, "CE"), leg(1, -k, "PE")
        row[f"call_{k}_iv_pct"] = c
        row[f"put_{k}_iv_pct"] = p
        row[f"skew_{k}_pp"] = p - c if c is not None and p is not None else None
        row[f"butterfly_{k}_pp"] = (p + c) / 2 - front if c is not None and p is not None else None
    return row


def _anchor(day):
    local = datetime.combine(date.fromisoformat(day), ANCHOR, IST)
    from volatility_lab.core.market_calendar import CalendarHorizonError, session_window

    try:
        window = session_window(local.date())
    except CalendarHorizonError:
        # Earlier calendars have no attested special session hours. Require an
        # actual weekday observation at the reference minute for older history.
        return local if local.year < 2023 and local.weekday() < 5 else None
    return local if window and window[0] <= local and local + timedelta(minutes=1) <= window[1] else None


def capture_surface(capture, symbol, *, cycle=None):
    """Extract the same daily observation directly from one archived Upstox snapshot."""
    default_cycle, _, instrument = LIVE_SPEC[symbol]
    cycle = cycle or default_cycle
    if cycle not in (default_cycle, "MONTH"):
        raise ValueError("unsupported expiry cycle")
    segment = instrument.split("_")[0] + "_FO|"
    if (capture.get("provider"), capture.get("mode")) != ("Upstox", "snapshot") or capture.get("status") not in (
        "complete",
        "partial",
    ):
        return None
    day = capture.get("day")
    catalogue = capture.get("catalogue") or {}
    if not day or catalogue.get("day") != day:
        return None
    anchor = _anchor(day)
    if anchor is None:
        return None
    try:
        completed_at = stamp(capture["retrieved_at"])
        available = stamp(capture.get("available_at", capture["retrieved_at"]))
    except (KeyError, ValueError):
        return None
    if available < completed_at:
        return None
    end = anchor + timedelta(minutes=1)
    scope = catalogue.get("indices", {}).get(symbol, {})
    expiries = scope.get("option_expiries") or []
    fut = {f.get("expiry") for f in scope.get("futures", []) if str(f.get("instrument_key", "")).startswith(segment)}
    contracts = scope.get("contracts") or {}
    monthly = {e for e in expiries if contracts.get(e, {}).get("weekly") is False} if contracts else fut
    if not (monthly or fut) or expiries != sorted(set(expiries)) or any(e < day for e in expiries):
        return None
    if cycle == "MONTH":
        expiries = [e for e in expiries if e in monthly]
    obs = defaultdict(list)
    for rec in capture.get("records", []):
        which, _, expiry = rec.get("label", "").partition("|")
        if which != symbol or expiry not in expiries[:3] or not isinstance(rec.get("data"), list):
            continue
        try:
            received = stamp(rec["retrieved_at"])
            observed = stamp(rec.get("chain_retrieved_at") or rec["retrieved_at"])
        except (TypeError, KeyError, ValueError):
            continue
        if not anchor <= observed <= received < end:
            continue
        if received > completed_at:
            return None
        ordinal = expiries.index(expiry) + 1
        for item in rec["data"]:
            if item.get("expiry") != expiry or item.get("underlying_key") != instrument:
                continue
            for field, side in (("call_options", "CE"), ("put_options", "PE")):
                leg = item.get(field) or {}
                if str(leg.get("instrument_key", "")).startswith(segment):
                    record = (
                        ordinal,
                        item.get("strike_price"),
                        side,
                        item.get("underlying_spot_price"),
                        (leg.get("option_greeks") or {}).get("iv"),
                        None,
                    )
                    obs[ordinal].append((observed, received, record, leg["instrument_key"]))
    if not obs.get(1):
        return None
    latest = []
    for records in obs.values():
        last = max(r[0] for r in records)
        latest.extend(r for r in records if r[0] == last)
    identities = defaultdict(set)
    for _, _, (ordinal, strike, side, *_), key in latest:
        identities[ordinal, strike, side].add(key)
    legs = [leg for _, _, leg, _ in latest if len(identities[leg[:3]]) == 1]
    return _surface(symbol, cycle, day, int(anchor.timestamp()), "upstox_live", available, legs, expiries[0])


def _database_files(path):
    if not path:
        return []
    p = Path(path)
    if p.is_file():
        return [p]
    if not p.is_dir():
        return []
    # An offline folder can hold one annual release per year, including Drive's
    # renamed copy. Multiple candidate versions of one year require disambiguation.
    years = {}
    for f in sorted(p.glob("*.duckdb")):
        match = re.fullmatch(r"broker_history_(\d{4})(?: \(\d+\))?\.duckdb", f.name)
        if match:
            year = int(match[1])
            if year in years:
                raise ValueError(f"multiple broker databases for {year}")
            years[year] = f
    return list(years.values())


# The database catalogue identifies ordinal by day. It does not record when that
# mapping was first known. Admit its native daily result only after that day.
_UPSTOX = """
WITH cal AS (
 SELECT session_day, ordinal,min(expiry) expiry FROM session_calendar
 WHERE symbol=$symbol AND cycle=$cycle AND ordinal IN (1,2,3)
 GROUP BY session_day,ordinal HAVING count(distinct expiry)=1 AND min(expiry)>=session_day
), points AS (
 SELECT q.*,iv_time_us//60000000*60 AS minute FROM quotes q
 WHERE symbol=$symbol AND iv_time_us >= $lo*1000000::BIGINT AND iv_time_us < $hi*1000000::BIGINT
 AND (iv_time_us//60000000)%1440=585 AND captured_us>=iv_time_us
 AND captured_us<((iv_time_us//60000000)+1)*60000000
), selected AS (
 SELECT p.*,c.ordinal FROM points p JOIN cal c ON c.session_day=CAST(DATE '1970-01-01'+((minute+19800)//86400)::INT AS VARCHAR)
 AND c.expiry=p.expiry
 QUALIFY dense_rank() OVER (PARTITION BY minute,c.ordinal ORDER BY iv_time_us DESC)=1
)
SELECT minute,ordinal,expiry,strike,side,min(spot) spot,min(iv_pct) iv_pct
FROM selected GROUP BY minute,ordinal,expiry,strike,side
HAVING count(DISTINCT (instrument,spot,iv_pct))=1
"""

_DHAN = """
WITH aliases AS (
 SELECT symbol,cycle,ordinal,minute,strike,side,min(selector) selector
 FROM rolling WHERE symbol=$symbol AND cycle=$cycle AND ordinal IN (1,2,3) AND minute >= $lo AND minute < $hi
 AND minute%86400=35100 GROUP BY ALL HAVING count(DISTINCT selector)=1
)
SELECT d.minute,d.ordinal,d.strike,d.side,d.spot,d.iv_pct,a.selector
FROM dhan_rolling_minutes d JOIN aliases a USING(symbol,cycle,ordinal,minute,strike,side)
WHERE d.symbol=$symbol AND d.cycle=$cycle AND d.ordinal IN (1,2,3) AND d.minute >= $lo AND d.minute < $hi
AND d.minute%86400=35100
"""


def _daily(con, symbol, cycle, lo, hi, review):
    params = dict(symbol=symbol, cycle=cycle, lo=lo, hi=hi)
    daily = {}
    native = defaultdict(list)
    for minute, ordinal, expiry, strike, side, spot, iv in con.execute(_UPSTOX, params).fetchall():
        native[minute].append((ordinal, expiry, strike, side, spot, iv))
    for minute, records in native.items():
        day = datetime.fromtimestamp(minute, IST).date()
        expiries = {r[1] for r in records if r[0] == 1}
        if len(expiries) != 1 or _anchor(day.isoformat()) is None:
            continue
        available = datetime.combine(day + timedelta(days=1), time.min, IST)
        row = _surface(
            symbol,
            cycle,
            day.isoformat(),
            minute,
            "upstox_live",
            available,
            [(r[0], *r[2:], None) for r in records],
            expiries.pop(),
        )
        if row:
            daily[row["date"]] = row
    if not review:
        return daily
    left, right = bounds(review["first"], review["last"])
    params.update(lo=max(lo, left), hi=min(hi, right))
    if params["lo"] >= params["hi"]:
        return daily
    front_expiries = dict()
    for session, expiry, method in con.execute(
        """
            SELECT session_day::VARCHAR, min(expiry), min(evidence_method) FROM expiry_links
            WHERE symbol=$symbol AND cycle=$cycle AND ordinal=1
              AND session_day BETWEEN CAST(to_timestamp($lo) AT TIME ZONE 'Asia/Kolkata' AS DATE)
                                  AND CAST(to_timestamp($hi-1) AT TIME ZONE 'Asia/Kolkata' AS DATE)
            GROUP BY session_day HAVING count(*)=1 AND try_cast(min(expiry) AS DATE)>=session_day
              AND min(evidence_method) IN ('calendar_and_traded_candles','dated_catalogue_and_changing_open_interest')
            """,
        params,
    ).fetchall():
        front_expiries[session] = (expiry, method)
    dhan = defaultdict(list)
    for minute, *leg in con.execute(_DHAN, params).fetchall():
        dhan[minute].append(leg)
    for minute, legs in dhan.items():
        day = datetime.fromtimestamp(minute, IST).date().isoformat()
        if day in daily or _anchor(day) is None:
            continue
        available = max(datetime.fromtimestamp(minute + 60, IST), review["reviewed"])
        expiry, method = front_expiries.get(day, (None, None))
        if expiry:
            available = max(available, datetime.combine(date.fromisoformat(day) + timedelta(days=1), time.min, IST))
        row = _surface(symbol, cycle, day, minute, "dhan_historical", available, legs, expiry, review, method)
        if row:
            daily[day] = row
    return daily


def daily_surface(symbol, *, cycle=None, db_path=None, calibration_path=None, start=None, end=None,
                  seed_path=None, seed_sha256=None):
    """Read source-labelled daily rows for a symbol, bounded by inclusive IST dates."""
    cycle = _cycle(symbol, cycle)
    files = _database_files(db_path or os.getenv("VOLAB_BROKER_HISTORY_DB"))
    seed_path = seed_path or os.getenv("VOLAB_IV_SURFACE_SEED")
    if not files and not seed_path:
        return []
    review = _review(calibration_path or os.getenv("VOLAB_IV_CALIBRATION"), symbol) if files else None
    lo, hi = bounds(start, end)
    days = {}
    for f in files:
        with read_release(f, attest=bool(review)) as (con, digest):
            verified = review if review and digest in review["releases"] else None
            batch = _daily(con, symbol, cycle, lo, hi, verified)
        if days.keys() & batch.keys():
            raise ValueError("duplicate session in annual history files")
        days.update(batch)
    if seed_path and cycle == SYMBOL_SPEC[symbol][0]:
        from volatility_lab.storage.surface_seed import load_seed

        rows = load_seed(seed_path, seed_sha256 or os.getenv("UNIFIED_IV_SEED_SHA256"))[symbol]
        for row in rows:
            if not lo <= row["minute"] < hi:
                continue
            # This pinned aggregate is the reviewed publication for its metrics.
            # Never use a second Dhan review to populate its missing legs.
            existing = days.get(row["date"])
            if existing is None or existing["source"] == "dhan_historical":
                days[row["date"]] = row
    return [days[day] for day in sorted(days)]


def fixed_leg_iv(symbol, expiry, strike, side, minute, *, as_of, db_path=None, calibration_path=None):
    """Read an identified contract's side IV for a closed minute, with no executable price.

    Dhan's session-wide expiry corroboration is retrospective. Both its calibration
    review and the whole evidence session must precede the supplied as-of time.
    """
    if symbol not in SYMBOL_SPEC or side not in ("CE", "PE") or not positive(strike):
        raise ValueError("invalid fixed option contract")
    if not isinstance(minute, int) or minute % 60:
        raise ValueError("minute must be UTC epoch seconds aligned to a minute")
    day = datetime.fromtimestamp(minute, IST).date()
    from volatility_lab.core.market_calendar import expiry_close
    if date.fromisoformat(expiry) < day or (day.isoformat() == expiry
            and datetime.fromtimestamp(minute, IST) >= expiry_close(expiry)):
        return None
    cutoff = stamp(as_of)
    bar_end = datetime.fromtimestamp(minute + 60, IST)
    if cutoff < bar_end:
        return None
    files = _database_files(db_path or os.getenv("VOLAB_BROKER_HISTORY_DB"))
    if not files:
        return None
    review = _review(calibration_path or os.getenv("VOLAB_IV_CALIBRATION"), symbol)
    params = dict(symbol=symbol, expiry=expiry, strike=strike, side=side, minute=minute)
    where = "symbol=$symbol AND expiry=$expiry AND strike=$strike AND side=$side AND minute=$minute"
    native, historical = set(), set()
    for f in files:
        with read_release(f, attest=bool(review)) as (con, digest):
            native.update(
                v
                for (v,) in con.execute(f"SELECT iv_pct FROM upstox_minute_ivs WHERE {where}", params).fetchall()
                if positive(v)
            )
            end_of_day = datetime.combine(day + timedelta(days=1), time.min, IST)
            if (
                not review
                or cutoff < max(review["reviewed"], end_of_day)
                or not review["first"] <= day.isoformat() <= review["last"]
                or digest not in review["releases"]
            ):
                continue
            # Contract view resolves expiry, canonical fixed-key view rejects
            # disagreements when weekly/monthly selectors refer to the same listing.
            rows = con.execute(
                f"""SELECT DISTINCT d.example_selector,d.iv_pct,d.cycle,d.ordinal,d.spot
                       FROM dhan_contract_minutes d JOIN dhan_unique_contract_minutes u
                       USING(symbol,expiry,strike,side,minute,iv_pct)
                       WHERE {where} AND d.expiry_source IN ('calendar_and_traded_candles','dated_catalogue_and_changing_open_interest')
                       AND (SELECT count(DISTINCT r.selector) FROM rolling r WHERE
                            (r.symbol,r.cycle,r.ordinal,r.strike,r.side,r.minute)=
                            (d.symbol,d.cycle,d.ordinal,d.strike,d.side,d.minute))=1""",
                params,
            ).fetchall()
            step = SYMBOL_SPEC[symbol][1]
            for name, raw, cycle, ordinal, spot in rows:
                center = _center(spot, step)
                if center is None or (strike - center) % step:
                    continue
                expected = _selector(cycle, ordinal, int((strike - center) / step), side)
                if name == expected and name in review["eligible"] and positive(raw):
                    historical.add(raw)
    if len(native) == 1:
        iv = next(iter(native))
        source, calibration, available = "upstox_live", None, bar_end
    elif not native and len(historical) == 1:
        iv = historical.pop() * review["scale"] + review["offset"]
        if not positive(iv):
            return None
        source, calibration, available = "dhan_historical", review["id"], max(end_of_day, review["reviewed"])
    else:
        return None
    return {
        **params,
        "iv_pct": iv,
        "source": source,
        "calibration_id": calibration,
        "available_at": available.isoformat(),
    }


def vrp_points(row, realized_vol_pct, *, rv_available_at):
    """ATM IV less aligned annual realized volatility, using an already available estimator."""
    if not finite(realized_vol_pct) or realized_vol_pct < 0:
        return None
    # The review timestamp may be later than the market observation.
    if stamp(rv_available_at).timestamp() > min(row["minute"] + 60, stamp(row["available_at"]).timestamp()):
        return None
    return row["atm_iv_pct"] - realized_vol_pct
