"""Replay timestamped options captures in memory for historical strategy research."""
from __future__ import annotations

from volatility_lab.backtest.contract_units import contract_units, positive_units, recorded_units, unambiguous_day_units
import copy
from volatility_lab.core.option_book import book_issue
from volatility_lab.core.freeze_policy import RULES, entry_decision
from volatility_lab.core.freeze_policy import entry_allowed as entry_allowed
import re
from uuid import uuid4
from datetime import datetime, timedelta, timezone
from typing import Any

import numpy as np
import pandas as pd
from volatility_lab.core.market_calendar import CalendarHorizonError, expiry_close, last_trading_day_on_or_before, session_window

try:
    import broker_charges
except ImportError:
    from . import broker_charges  # type: ignore

try:
    from market_calendar import HOLIDAYS as CALENDAR_HOLIDAYS
except ImportError:
    from .market_calendar import HOLIDAYS as CALENDAR_HOLIDAYS  # type: ignore


MIN_FORWARD_DATE = "2026-11-11"
IST_TZ = timezone(timedelta(hours=5, minutes=30))
MAX_FORWARD_QUOTE_AGE_SECONDS = 120


def _parse_aware_timestamp(value: datetime | str | None) -> datetime | None:
    if isinstance(value, datetime):
        parsed = value
    elif isinstance(value, (int, float)) and np.isfinite(value):
        try:
            epoch = float(value)
            parsed = datetime.fromtimestamp(epoch / 1000.0 if epoch > 1e11 else epoch, tz=timezone.utc)
        except (OverflowError, OSError, ValueError):
            return None
    elif isinstance(value, str) and value.strip():
        try:
            normalized = value.strip()
            if normalized.isdigit() and len(normalized) in (10, 13):
                epoch = int(normalized)
                parsed = datetime.fromtimestamp(epoch / 1000.0 if len(normalized) == 13 else epoch, tz=timezone.utc)
            else:
                parsed = datetime.fromisoformat(normalized.replace("Z", "+00:00"))
        except ValueError:
            return None
    else:
        return None
    if parsed.tzinfo is None:
        return None
    return parsed.astimezone(IST_TZ)


def _quote_timestamp_is_fresh(observed: datetime | str | None, reference: datetime | str | None) -> bool:
    observed_dt = _parse_aware_timestamp(observed)
    reference_dt = _parse_aware_timestamp(reference)
    if observed_dt is None or reference_dt is None:
        return False
    age_seconds = (reference_dt - observed_dt).total_seconds()
    return 0.0 <= age_seconds <= MAX_FORWARD_QUOTE_AGE_SECONDS


def _quote_event_timestamp(market_data: dict[str, Any]) -> datetime | str | None:
    """Read an instrument/feed event time; retrieval time is deliberately excluded."""
    for key in ("quote_timestamp", "feed_timestamp", "currentTs", "ts"):
        if market_data.get(key) is not None:
            return market_data[key]
    return None


def _iv_percent(value: Any) -> float | None:
    """Read Upstox option_greeks.iv in percentage points, including low positive IV."""
    try:
        iv = float(value)
    except (TypeError, ValueError, OverflowError):
        return None
    if not np.isfinite(iv) or iv <= 0.0 or iv > 500.0:
        return None
    return iv


def _risk_vol_metrics(payload: dict[str, Any], symbol: str, session_day: str) -> tuple[float | None, float | None]:
    metrics = payload.get("risk_metrics")
    item = metrics.get(symbol) if isinstance(metrics, dict) else None
    if not isinstance(item, dict):
        return None, None
    as_of = str(item.get("as_of") or "")[:10]
    try:
        previous = last_trading_day_on_or_before(
            datetime.fromisoformat(session_day).date() - timedelta(days=1), include_special=True
        )
    except ValueError:
        return None, None
    if as_of != previous.isoformat() or item.get("units") not in (None, "annualized_percent"):
        return None, None
    for key in ("retrieved_at", "available_at"):
        if key in item:
            arrival = _parse_aware_timestamp(item[key])
            decision = _parse_aware_timestamp(payload.get("available_at") or payload.get("retrieved_at"))
            if arrival is None or decision is None or arrival > decision:
                return None, None
    # Legacy native capture schema also stores HV in annualized percentage points.
    return _iv_percent(item.get("hv10")), _iv_percent(item.get("hv30"))


def _build_strike_quote_map(chain_rows: list[dict[str, Any]]) -> dict[int, dict[str, Any]]:
    strike_map: dict[int, dict[str, Any]] = {}
    for row in chain_rows or []:
        if not isinstance(row, dict):
            continue
        try:
            k_val = int(float(row.get("strike_price") or row.get("strike") or row.get("k") or 0))
        except (TypeError, ValueError, OverflowError):
            continue
        if k_val <= 0:
            continue
        if "call_options" in row or "put_options" in row:
            call = row.get("call_options") or {}
            put = row.get("put_options") or {}
            cm = call.get("market_data") or {} if isinstance(call, dict) else {}
            pm = put.get("market_data") or {} if isinstance(put, dict) else {}
            cg = call.get("option_greeks") or {} if isinstance(call, dict) else {}
            pg = put.get("option_greeks") or {} if isinstance(put, dict) else {}
            cm = cm if isinstance(cm, dict) else {}
            pm = pm if isinstance(pm, dict) else {}
            cg = cg if isinstance(cg, dict) else {}
            pg = pg if isinstance(pg, dict) else {}
            values = {
                "cLtp": cm.get("ltp"), "pLtp": pm.get("ltp"),
                "cBid": cm.get("bid_price"), "cAsk": cm.get("ask_price"),
                "cBidQty": cm.get("bid_qty"), "cAskQty": cm.get("ask_qty"),
                "pBid": pm.get("bid_price"), "pAsk": pm.get("ask_price"),
                "pBidQty": pm.get("bid_qty"), "pAskQty": pm.get("ask_qty"),
                "cDelta": cg.get("delta"), "pDelta": pg.get("delta"),
                "cIv": cg.get("iv"), "pIv": pg.get("iv"),
            }
            quote_timestamps = {
                "cQuoteTimestamp": _quote_event_timestamp(cm),
                "pQuoteTimestamp": _quote_event_timestamp(pm),
            }
        else:
            values = {
                "cLtp": row.get("cLtp") or row.get("call_ltp"),
                "pLtp": row.get("pLtp") or row.get("put_ltp"),
                "cBid": row.get("cBid"), "cAsk": row.get("cAsk"),
                "cBidQty": row.get("cBidQty"), "cAskQty": row.get("cAskQty"),
                "pBid": row.get("pBid"), "pAsk": row.get("pAsk"),
                "pBidQty": row.get("pBidQty"), "pAskQty": row.get("pAskQty"),
                "cDelta": row.get("cDelta"), "pDelta": row.get("pDelta"),
                "cIv": row.get("cIv") or row.get("iv"),
                "pIv": row.get("pIv") or row.get("iv"),
            }
            quote_timestamps = {
                "cQuoteTimestamp": row.get("cQuoteTimestamp") or row.get("c_quote_timestamp"),
                "pQuoteTimestamp": row.get("pQuoteTimestamp") or row.get("p_quote_timestamp"),
            }
        normalized: dict[str, Any] = {}
        for name, value in values.items():
            try:
                parsed = float(value or 0.0)
            except (TypeError, ValueError, OverflowError):
                parsed = 0.0
            normalized[name] = parsed if np.isfinite(parsed) else 0.0
        normalized.update(quote_timestamps)
        strike_map[k_val] = normalized
    return strike_map


def basket_depth_claims(symbol, expiry, legs, lot_units, quotes, exiting, decision, used):
    """Return an atomic set of depth reservations for a single simulated basket."""
    claims = {}
    events = []
    for leg in legs:
        strike, kind = int(leg["strike"]), leg["type"]
        prefix = "c" if kind == "CE" else "p"
        node = quotes.get(strike, {})
        event = _parse_aware_timestamp(node.get(prefix + "QuoteTimestamp"))
        if not _quote_timestamp_is_fresh(event, decision):
            return None
        side = "Ask" if (leg["side"] > 0) != exiting else "Bid"
        key = f"{symbol}|{expiry}|{strike}|{kind}|{side}|{event.isoformat()}"
        quantity = claims.get(key, 0) + lot_units * int(leg.get("mult", 1))
        if used.get(key, 0) + quantity > node.get(prefix + side + "Qty", 0):
            return None
        claims[key] = quantity
        events.append(event)
    if not events or (max(events) - min(events)).total_seconds() > 2:
        return None
    return claims


def consume_depth(used, claims):
    for key, quantity in claims.items():
        used[key] = used.get(key, 0) + quantity


def _executable_quote(
    node: dict[str, Any] | None,
    kind: str,
    side: int,
    quantity: int,
    is_exit: bool,
    *,
    reference_timestamp: datetime | str | None = None,
    require_event_timestamp: bool = False,
) -> float:
    if not node:
        return 0.0
    prefix = "c" if kind == "CE" else "p"
    if require_event_timestamp and not _quote_timestamp_is_fresh(
        node.get(prefix + "QuoteTimestamp"), reference_timestamp
    ):
        return 0.0
    bid, ask = node.get(prefix + "Bid"), node.get(prefix + "Ask")
    bid_qty, ask_qty = node.get(prefix + "BidQty"), node.get(prefix + "AskQty")
    if book_issue(bid, ask, bid_qty, ask_qty):
        return 0.0
    bid, ask, bid_qty, ask_qty = map(float, (bid, ask, bid_qty, ask_qty))
    is_buy = (side < 0) if is_exit else (side > 0)
    depth = ask_qty if is_buy else bid_qty
    return ask if is_buy and depth >= quantity else bid if not is_buy and depth >= quantity else 0.0

# Keep session gates aligned with the maintained NSE calendar rather than a
# partial second copy that can silently open an exchange holiday.
NSE_HOLIDAYS: set[str] = {day.isoformat() for day in CALENDAR_HOLIDAYS}


STRATEGY_CAPITAL_PER_LOT: dict[str, dict[str, int]] = {
    "NIFTY": {"S1": 28037, "S2": 56074, "S3": 28037, "S4": 56074, "S5": 28037, "S6": 56074},
    "BANKNIFTY": {"S1": 26570, "S2": 46718, "S3": 26570, "S4": 53140, "S5": 26570, "S6": 53140},
}

STRATEGY_NAMES: dict[str, str] = {
    "S1": "S1 · VRP Harvest Iron Condor",
    "S2": "S2 · Gamma Expansion Long Straddle",
    "S3": "S3 · Post-Event Front-Week Crush Fly",
    "S4": "S4 · Put-weighted Skew Condor",
    "S5": "S5 · Intraday Theta Iron Butterfly",
    "S6": "S6 · Synthetic Basis Skewed Condor",
}

ARMED_TABLE_MESSAGE = (
    "No eligible positions in the current ledger · Entries require validated, timestamped option books "
    "and current risk metrics after 09:20 IST."
)

ARMED_TOAST_MESSAGE = (
    "Forward-test gate is armed; entries require a valid session timestamp and fresh exchange quote timestamps."
)

CLEAN_SLATE_LEDGER: dict[str, Any] = {
    "schema": 2,
    "version": "forward-test-v20.1-event-time-gated",
    "provenance_schema": "event-quotes-v1",
    "inception_date": "2026-11-11",
    "min_trigger_date": "2026-11-11",
    "updated_at": "2026-11-10T13:15:00+05:30",
    "status": "ARMED_WAITING_FOR_NEXT_SESSION",
    "open_positions": [],
    "closed_trades": [],
    "intraday_mtm_series": [],
}


def get_nse_market_status_ist(now_dt: datetime | str | None = None) -> dict[str, Any]:
    """Return IST market session status (09:15-15:30 IST on NSE trading days)."""
    if now_dt is None:
        ist_now = datetime.now(IST_TZ)
    elif isinstance(now_dt, str):
        s = now_dt.strip()
        if s.endswith("Z"):
            s = s[:-1] + "+00:00"
        try:
            dt_parsed = datetime.fromisoformat(s)
        except ValueError:
            try:
                dt_parsed = datetime.strptime(s[:10], "%Y-%m-%d").replace(hour=13, minute=15, tzinfo=IST_TZ)
            except Exception:
                dt_parsed = datetime.now(IST_TZ)
        if dt_parsed.tzinfo is None:
            dt_parsed = dt_parsed.replace(tzinfo=IST_TZ)
        ist_now = dt_parsed.astimezone(IST_TZ)
    elif isinstance(now_dt, datetime):
        ist_now = (now_dt.replace(tzinfo=IST_TZ) if now_dt.tzinfo is None else now_dt.astimezone(IST_TZ))
    else:
        ist_now = datetime.now(IST_TZ)

    iso_day = ist_now.strftime("%Y-%m-%d")
    mins = ist_now.hour * 60 + ist_now.minute
    hm_str = ist_now.strftime("%H:%M")
    time_label = ist_now.strftime("%d %b %H:%M IST")

    is_weekend = ist_now.weekday() >= 5
    is_holiday = iso_day in NSE_HOLIDAYS
    try:
        window = session_window(ist_now)
    except CalendarHorizonError:
        window = None
    in_hours = window is not None and window[0] <= ist_now.replace(second=0, microsecond=0) <= window[1]
    is_open = in_hours
    return {
        "open": is_open,
        "isOpen": is_open,
        "isoDay": iso_day,
        "day": iso_day,
        "mins": mins,
        "hm": hm_str,
        "time_label": time_label,
        "reason": "OPEN" if is_open else ("HOLIDAY" if is_holiday else ("WEEKEND" if is_weekend else "OFF_HOURS")),
    }


getNseMarketStatusIST = get_nse_market_status_ist


def _forward_record_session_date(item: dict[str, Any]) -> str | None:
    """Return a forward-ledger session date only when it is parseable and in scope."""
    if not isinstance(item, dict):
        return None
    s_date = str(item.get("session_date") or item.get("date") or "").strip()[:10]
    try:
        datetime.strptime(s_date, "%Y-%m-%d")
    except ValueError:
        return None
    return s_date if s_date >= MIN_FORWARD_DATE else None


def is_valid_forward_record(item: dict[str, Any]) -> bool:
    """Accept only correctly dated, in-session forward entries from 09:20 through 15:14 IST."""
    if item.get('integrity_status') == 'UNVERIFIED_RECORD' or item.get('provenance_status') == 'LEGACY_UNVERIFIED':
        return False
    s_date = _forward_record_session_date(item)
    if s_date is None:
        return False
    session_day = datetime.strptime(s_date, "%Y-%m-%d").date()
    trig = str(item.get("triggerTime") or item.get("trigTime") or item.get("entryTime") or "").strip()
    parsed = _parse_aware_timestamp(trig)
    if parsed is not None:
        if parsed.date() != session_day:
            return False
        trigger_minutes = parsed.hour * 60 + parsed.minute
    else:
        if re.match(r"^\d{4}-\d{2}-\d{2}T", trig):
            return False  # ISO trigger timestamps must carry an explicit timezone.
        hm = re.search(r"(?<!\d)(\d{1,2}):(\d{2})(?:\s*IST)?\b", trig, flags=re.IGNORECASE)
        if not hm:
            return False
        trigger_minutes = int(hm.group(1)) * 60 + int(hm.group(2))
        month_day = re.search(r"\b(\d{1,2})\s+([A-Za-z]{3})\b", trig)
        if month_day:
            try:
                parsed_day = datetime.strptime(
                    f"{month_day.group(1)} {month_day.group(2)} {session_day.year}", "%d %b %Y"
                ).date()
            except ValueError:
                return False
            if parsed_day != session_day:
                return False
    if trigger_minutes < 560 or trigger_minutes >= 915:
        return False
    return True


def _retain_forward_records(records: Any, *, open_position: bool) -> list[dict[str, Any]]:
    """Retain in-scope records and make malformed provenance visible, never silent."""
    retained: list[dict[str, Any]] = []
    for item in records or []:
        if not isinstance(item, dict) or _forward_record_session_date(item) is None:
            continue
        saved = copy.deepcopy(item)
        if not is_valid_forward_record(saved):
            saved["integrity_status"] = "UNVERIFIED_RECORD"
            saved["freshness"] = "STALE"
            saved["staleReason"] = (
                "Forward record lacks a verifiable in-session trigger timestamp; "
                "automatic marking and exit are withheld."
            )
            if open_position:
                saved["manual_reconciliation_required"] = True
        retained.append(saved)
    return retained


def sanitize_forward_ledger(raw_ledger: dict[str, Any] | None) -> dict[str, Any]:
    """Preserve in-scope records while flagging, rather than dropping, bad provenance."""
    base = copy.deepcopy(CLEAN_SLATE_LEDGER)
    if not isinstance(raw_ledger, dict):
        return base
    open_pos = _retain_forward_records(raw_ledger.get("open_positions"), open_position=True)
    closed_tr = _retain_forward_records(raw_ledger.get("closed_trades"), open_position=False)
    # Legacy entries predate feed-time gating. A session timestamp is not evidence
    # of executable entry/exit books; keep the archive without upgrading that claim.
    legacy = (raw_ledger.get('schema') == 1
              or str(raw_ledger.get('version', '')).startswith('forward-test-v19')
              or raw_ledger.get('provenance_schema') != 'event-quotes-v1')
    if legacy:
        for row in open_pos + closed_tr:
            row.update(integrity_status='UNVERIFIED_RECORD', provenance_status='LEGACY_UNVERIFIED',
                       freshness='STALE', staleReason='Legacy ledger lacks verifiable entry/exit quote evidence.')
        for row in open_pos:
            row['manual_reconciliation_required'] = True
    mtm_series = [
        pt for pt in (raw_ledger.get("intraday_mtm_series") or [])
        if isinstance(pt, dict) and str(pt.get("session_date") or pt.get("date") or MIN_FORWARD_DATE)[:10] >= MIN_FORWARD_DATE
    ]
    if legacy:
        mtm_series = [dict(pt, gross_mtm=None, net_mtm=None, integrity_status='UNVERIFIED_RECORD') for pt in mtm_series]
    base["updated_at"] = str(raw_ledger.get("updated_at") or base["updated_at"])
    base["open_positions"] = open_pos
    base["closed_trades"] = closed_tr
    base["intraday_mtm_series"] = mtm_series
    base["consumed_book_depth"] = dict(raw_ledger.get("consumed_book_depth", {}))
    if "_ledger_revision" in raw_ledger:
        base["_ledger_revision"] = raw_ledger["_ledger_revision"]
    if any(p.get("integrity_status") == 'UNVERIFIED_RECORD' for p in open_pos + closed_tr):
        base["status"] = "INTEGRITY_REVIEW_REQUIRED"
    elif open_pos or closed_tr:
        base["status"] = str(raw_ledger.get("status") or "ACTIVE_FORWARD_TESTING")
    else:
        base["status"] = "ARMED_WAITING_FOR_NEXT_SESSION"
    return base


def compute_position_charges(day: str, symbol: str, legs: list[dict[str, Any]], lots: int = 1, include_exit: bool = True, exit_day: str | None = None, *, lot_size: int | None = None) -> float:
    """Compute exact Upstox statutory + brokerage charges for a multi-leg option position."""
    # Legacy standalone fee calls accepted a date without an expiry. Engine calls pass the entry size.
    units = positive_units(lot_size) if lot_size is not None else unambiguous_day_units(symbol, day)
    if units is None:
        raise ValueError("Invalid option contract lot size")
    count = positive_units(lots)
    if count is None:
        raise ValueError("Invalid option lot count")
    lot_qty = units * count
    exchange = broker_charges.exchange_for_symbol(symbol)
    total = 0.0
    for leg in legs:
        mult = int(leg.get("mult", 1))
        qty = lot_qty * mult
        side = int(leg.get("side", -1))
        e_px = float(leg.get("entryPx", 0.0))
        x_px = float(leg.get("exitPx", leg.get("curPx", e_px)))
        c_open = broker_charges.charge(day, "opt", e_px, qty, "sell" if side < 0 else "buy", brokerage=20.0, exchange=exchange)
        total += sum(c_open.values())
        if include_exit:
            c_close = broker_charges.charge(exit_day or day, "opt", x_px, qty, "buy" if side < 0 else "sell", brokerage=20.0, exchange=exchange)
            total += sum(c_close.values())
    return round(total, 2)


def build_strategy_legs(symbol: str, atm_strike: int, strat_code: str) -> list[dict[str, Any]]:
    """Build canonical option leg definitions around ATM strike K for S1-S6."""
    sym = str(symbol).upper()
    K = int(atm_strike)
    if sym == "NIFTY":
        w_short, w_long, fly_wing, tight_wing = 200, 500, 350, 250
        r_short, r_long = 150, 450
    else:
        w_short, w_long, fly_wing, tight_wing = 400, 1000, 700, 500
        r_short, r_long = 300, 900

    if strat_code == "S1":
        return [
            {"side": -1, "mult": 1, "strike": K + w_short, "type": "CE"},
            {"side": -1, "mult": 1, "strike": K - w_short, "type": "PE"},
            {"side": 1, "mult": 1, "strike": K + w_long, "type": "CE"},
            {"side": 1, "mult": 1, "strike": K - w_long, "type": "PE"},
        ]
    if strat_code == "S2":
        return [
            {"side": 1, "mult": 1, "strike": K, "type": "CE"},
            {"side": 1, "mult": 1, "strike": K, "type": "PE"},
        ]
    if strat_code == "S3":
        return [
            {"side": -1, "mult": 1, "strike": K, "type": "CE"},
            {"side": -1, "mult": 1, "strike": K, "type": "PE"},
            {"side": 1, "mult": 1, "strike": K + fly_wing, "type": "CE"},
            {"side": 1, "mult": 1, "strike": K - fly_wing, "type": "PE"},
        ]
    if strat_code == "S4":
        return [
            {"side": -1, "mult": 2, "strike": K - r_short, "type": "PE"},
            {"side": 1, "mult": 2, "strike": K - r_long, "type": "PE"},
            {"side": -1, "mult": 1, "strike": K + tight_wing, "type": "CE"},
            {"side": 1, "mult": 1, "strike": K + tight_wing + (w_long - w_short), "type": "CE"},
        ]
    if strat_code == "S5":
        return [
            {"side": -1, "mult": 1, "strike": K, "type": "CE"},
            {"side": -1, "mult": 1, "strike": K, "type": "PE"},
            {"side": 1, "mult": 1, "strike": K + tight_wing, "type": "CE"},
            {"side": 1, "mult": 1, "strike": K - tight_wing, "type": "PE"},
        ]
    if strat_code == "S6":
        return [
            {"side": -1, "mult": 2, "strike": K + r_short, "type": "CE"},
            {"side": 1, "mult": 2, "strike": K + r_long, "type": "CE"},
            {"side": -1, "mult": 1, "strike": K - tight_wing, "type": "PE"},
            {"side": 1, "mult": 1, "strike": K - tight_wing - (w_long - w_short), "type": "PE"},
        ]
    raise ValueError(f"Unknown strategy code: {strat_code}")


def expiry_payoff(legs, units):
    """Expiry bounds (INR, before fees) on nonnegative spot. None denotes an unbounded tail."""
    premium = -sum(leg["side"] * leg.get("mult", 1) * leg["entryPx"] for leg in legs)
    strikes = sorted({0, *(leg["strike"] for leg in legs)})

    def pnl(spot):
        total = premium
        for leg in legs:
            direction = 1 if leg["type"] == "CE" else -1
            intrinsic = max(0, direction * (spot - leg["strike"]))
            total += leg["side"] * leg.get("mult", 1) * intrinsic
        return total

    values = [pnl(strike) for strike in strikes]
    roots = [strike for strike, value in zip(strikes, values) if abs(value) < 1e-9]
    for left, right, low, high in zip(strikes, strikes[1:], values, values[1:]):
        if low * high < 0:
            roots.append(left - low * (right - left) / (high - low))
    slope = sum(leg["side"] * leg.get("mult", 1) for leg in legs if leg["type"] == "CE")
    if slope and -values[-1] / slope > 0:
        roots.append(strikes[-1] - values[-1] / slope)
    return {
        "netPremiumPoints": round(premium, 8),
        "netPremium": round(premium * units, 2),
        "maxProfit": None if slope > 0 else round(max(0, max(values)) * units, 2),
        "maxLoss": None if slope < 0 else round(max(0, -min(values)) * units, 2),
        "breakEvens": sorted({round(strike, 4) for strike in roots}),
    }



def format_legs_summary(legs: list[dict[str, Any]], mode: str = "entry") -> str:
    """Format option legs into concise trader notation."""
    parts = []
    for l in legs:
        prefix = ("S" if int(l.get("side", -1)) < 0 else "B") + (str(l.get("mult", 1)) if int(l.get("mult", 1)) > 1 else "")
        strike = int(l.get("strike", 0))
        otype = str(l.get("type", "CE"))
        epx = float(l.get("entryPx", 0.0))
        cpx = float(l.get("exitPx", l.get("curPx", epx)))
        if mode == "entry":
            parts.append(f"{prefix} {strike}{otype} @ ₹{epx:.1f}")
        elif mode == "current":
            parts.append(f"{strike}{otype}: ₹{cpx:.1f}")
        else:
            parts.append(f"{prefix} {strike}{otype} ({epx:.1f}→{cpx:.1f})")
    return " / ".join(parts)


def evaluate_strategies_for_chain(
    symbol: str,
    expiry: str,
    spot: float,
    chain_rows: list[dict[str, Any]],
    hv10: float | None,
    hv30: float | None,
    dte: int,
    fut_price: float | None = None,
    rev25: float | None = None,
    bfly25: float | None = None,
    lots: int = 1,
    date_str: str = "2026-11-11",
    trig_time_str: str = "11 Nov 09:20 IST",
    forward_basis: float | None = None,
    quote_reference: datetime | str | None = None,
    require_event_timestamps: bool = False,
    decision_minute: int | None = None,
    calendar_dte: float | None = None,
    catalogue: dict | None = None,
    decision_rows: dict[str, dict] | None = None,
) -> list[dict[str, Any]]:
    """Evaluate all 6 quantitative strategies (S1-S6) on a real Upstox option chain."""
    sym = str(symbol).upper()
    step = 50 if sym == "NIFTY" else 100
    units, unit_source = contract_units(sym, expiry, date_str, catalogue)
    if not np.isfinite(float(spot)) or float(spot) <= 0:
        return []
    K = int(np.floor(float(spot) / step + 0.5) * step)

    strike_map = _build_strike_quote_map(chain_rows)

    if K not in strike_map:
        for row in (decision_rows or {}).values():
            row["reason"] = "atm_strike_unavailable"
        # Data integrity gate: cannot evaluate setups without valid ATM strikes
        return []

    atm_node = strike_map[K]
    c_iv = _iv_percent(atm_node.get("cIv"))
    p_iv = _iv_percent(atm_node.get("pIv"))
    if c_iv is None or p_iv is None:
        for row in (decision_rows or {}).values():
            row["reason"] = "atm_iv_unavailable"
        return []
    if require_event_timestamps and not all(
        _quote_timestamp_is_fresh(atm_node.get(prefix + "QuoteTimestamp"), quote_reference)
        for prefix in ("c", "p")
    ):
        for row in (decision_rows or {}).values():
            row["reason"] = "atm_quote_time_unavailable"
        return []

    iv = round(0.5 * (c_iv + p_iv), 2)
    try:
        hv10_value = float(hv10) if hv10 is not None else np.nan
    except (TypeError, ValueError, OverflowError):
        hv10_value = np.nan
    try:
        hv30_value = float(hv30) if hv30 is not None else np.nan
    except (TypeError, ValueError, OverflowError):
        hv30_value = np.nan
    hv10_valid = np.isfinite(hv10_value) and 0.0 < hv10_value <= 500.0
    hv30_valid = np.isfinite(hv30_value) and 0.0 < hv30_value <= 500.0
    vrp30 = round(iv - hv30_value, 2) if hv30_valid else np.nan
    vrp10 = round(iv - hv10_value, 2) if hv10_valid else np.nan
    try:
        basis = float(forward_basis) if forward_basis is not None else np.nan
    except (TypeError, ValueError, OverflowError):
        basis = np.nan
    if not np.isfinite(basis):
        basis = np.nan

    # Broker-reported signed option delta; use absolute delta for interpolation.
    from option_math import delta_iv
    wing_rows = []
    for node in strike_map.values():
        for prefix, kind in [('c', 'CE'), ('p', 'PE')]:
            delta = node[prefix + 'Delta']
            wing_iv = _iv_percent(node[prefix + 'Iv'])
            if not wing_iv or not (0 < delta * (1 if kind == 'CE' else -1) < 1):
                continue
            if require_event_timestamps and not _quote_timestamp_is_fresh(node[prefix + 'QuoteTimestamp'], quote_reference):
                continue
            wing_rows.append({'option_type': kind, 'delta': delta, 'iv': wing_iv})
    surface = pd.DataFrame(wing_rows, columns=['option_type', 'delta', 'iv'])
    p25_iv, c25_iv = (delta_iv(surface, kind, .25) for kind in ('PE', 'CE'))
    wings_valid = np.isfinite(p25_iv) and np.isfinite(c25_iv)
    rev25_value = p25_iv - c25_iv
    bfly25_value = (p25_iv + c25_iv) / 2 - iv

    trig_defs = [
        ("S1", hv30_valid and vrp30 >= 1.50 and hv30_value <= 16.5 and 2 <= dte <= 35,
         f"IV {iv:.2f}% · HV30 {hv30_value:.2f}% · VRP {vrp30:+.2f} pp" if hv30_valid else f"IV {iv:.2f}% · HV30 unavailable"),
        ("S2", hv10_valid and hv30_valid and (vrp30 <= -0.25 or iv < hv10_value),
         f"IV {iv:.2f}% · HV10 {hv10_value:.2f}% · IV−HV10 {vrp10:+.2f} pp" if hv10_valid and hv30_valid else "IV/HV inputs unavailable"),
        ("S3", hv30_valid and iv >= 15.2 and vrp30 >= 1.0 and dte <= 22,
         f"ATM IV {iv:.2f}% · VRP {vrp30:+.2f} pp · DTE {dte}d" if hv30_valid else f"ATM IV {iv:.2f}% · HV30 unavailable"),
        ("S4", wings_valid and np.isfinite(rev25_value) and rev25_value >= 1.50 and dte >= 5,
         f"RR25 {rev25_value:+.2f} pp · BF25 {bfly25_value:+.2f} pp" if wings_valid else "25-delta wing IV unavailable"),
        ("S5", hv10_valid and vrp10 >= 0.80 and dte <= 16,
         f"IV−HV10 {vrp10:+.2f} pp · HV10 {hv10_value:.2f}% · DTE {dte}d" if hv10_valid else "HV10 unavailable"),
        ("S6", (np.isfinite(basis) and abs(basis) >= (10.0 if sym == "NIFTY" else 35.0))
         or (wings_valid and np.isfinite(bfly25_value) and abs(bfly25_value) >= 0.25),
         f"Forward basis {basis:+.1f} pts · BF25 {bfly25_value:+.2f} pp" if np.isfinite(basis) and np.isfinite(bfly25_value)
         else (f"BF25 {bfly25_value:+.2f} pp" if wings_valid and np.isfinite(bfly25_value) else "Validated forward basis and 25-delta wing IV unavailable")),
    ]

    results = []
    for s_code, is_trig, metrics_txt in trig_defs:
        receipt = (decision_rows or {}).get(s_code)
        if decision_minute is not None:
            outcome, reason = entry_decision(s_code, minute=decision_minute, dte=calendar_dte, vrp=vrp30,
                                             hv30=hv30_value, rr25=rev25_value, session_day=date_str)
            is_trig = outcome == "qualified"
            if receipt is not None:
                receipt.update(outcome=outcome, reason=reason)
        if units is None:
            if is_trig and receipt is not None:
                receipt.update(outcome="inputs_unavailable", reason="contract_lot_size_unavailable")
            continue
        lot_qty = units * max(1, int(lots))
        legs = build_strategy_legs(sym, K, s_code)
        has_missing_quote = False
        for l in legs:
            k_target = l["strike"]
            node = strike_map.get(k_target)
            px = _executable_quote(
                node, l["type"], int(l["side"]), lot_qty * int(l.get("mult", 1)), False,
                reference_timestamp=quote_reference,
                require_event_timestamp=require_event_timestamps,
            )
            if not px:
                has_missing_quote = True
                break
            if require_event_timestamps:
                l['entryQuoteAt'] = _parse_aware_timestamp(node['cQuoteTimestamp' if l['type'] == 'CE' else 'pQuoteTimestamp']).isoformat()
            l["entryPx"] = round(px, 2)
            l["curPx"] = round(px, 2)

        if has_missing_quote:
            if receipt is not None and is_trig:
                receipt.update(outcome="inputs_unavailable", reason="entry_book_unavailable")
            # Data Integrity: NEVER substitute estimated or fabricated prices.
            # Skip setup entry entirely when real quote is unavailable.
            continue

        cap_base = STRATEGY_CAPITAL_PER_LOT.get(sym, STRATEGY_CAPITAL_PER_LOT["NIFTY"])[s_code] * max(1, int(lots))
        payoff = expiry_payoff(legs, lot_qty)
        premium = payoff['netPremium']
        if (s_code == 'S2' and premium >= 0) or (s_code != 'S2' and premium <= 0):
            if receipt is not None and is_trig:
                receipt.update(outcome="entry_ineligible", reason="premium_sign")
            continue
        cap = max(cap_base, -premium)

        chg = compute_position_charges(date_str, sym, legs, lots=lots, include_exit=True, lot_size=units)
        results.append({
            "id": f"OPEN-{date_str.replace('-', '')}-{sym[:3]}-{expiry.replace('-', '')[4:]}-{s_code}",
            "date": date_str,
            "session_date": date_str,
            "trigTime": trig_time_str,
            "triggerTime": f"{date_str}T09:20:00+05:30",
            "markedAt": trig_time_str,
            "sym": sym,
            "exp": expiry,
            "kind": "Weekly" if dte <= 10 or expiry in ("2026-11-17", "2026-12-01", "2026-12-08") else "Monthly",
            "dte": int(dte),
            "frontScope": (sym == "NIFTY" and expiry in ("2026-11-17", "2026-11-23")) or (sym == "BANKNIFTY" and expiry == "2026-11-23"),
            "strat": s_code,
            "stratName": STRATEGY_NAMES[s_code],
            "triggered": bool(is_trig),
            "metrics": metrics_txt,
            "legs": legs,
            "capital": cap,
            **payoff,
            "lots": max(1, int(lots)),
            "lot_size": units,
            "lot_size_source": unit_source,
            "maxCredit": max(0.0, premium),
            "entryIv": iv,
            "entry_vrp_pp": float(vrp30) if hv30_valid else None,
            "curIv": iv,
            "grossMtm": 0.0,
            "estCharges": chg,
            "netMtm": round(-chg, 2),
        })
    return results


def exit_thresholds(strategy, cap, max_cr, max_loss, sl_rule, tp_rule):
    """Gross P&L levels for the selected exit policy, in rupees."""
    sl_thresh = None
    if sl_rule == "SL_25_CAP":
        sl_thresh = -0.25 * cap
    elif sl_rule == "SL_50_MAXLOSS" and max_loss is not None:
        sl_thresh = -0.50 * max_loss
    elif sl_rule == "SL_30_IV" and max_loss is not None:
        sl_thresh = -0.35 * max_loss

    tp_thresh = None
    if strategy == "S2" and max_loss is None:
        return sl_thresh, None
    if tp_rule in ("TP_50_30", "TP_50_75"):
        tp_thresh = (0.30 * max_loss) if strategy == "S2" else (0.50 * max_cr)
    elif tp_rule == "TP_75":
        tp_thresh = (0.50 * max_loss) if strategy == "S2" else (0.75 * max_cr)

    return sl_thresh, tp_thresh


def scheduled_exit_at(session_day: str, expiry: str, holding: str) -> datetime:
    """Regular close-out is 15:15; short special sessions use close minus 15 minutes."""
    day = datetime.fromisoformat(session_day).date()
    if holding == "positional":
        day = datetime.fromisoformat(expiry).date() - timedelta(days=1)
        while not session_window(day):
            day -= timedelta(days=1)
    window = session_window(day)
    if not window:
        raise ValueError(f"No sourced trading hours for {day}")
    return max(window[0], min(datetime.combine(day, datetime.min.time(), tzinfo=IST_TZ)
                              + timedelta(hours=15, minutes=15), window[1] - timedelta(minutes=15)))


def _is_due(position, reference, legacy_close):
    stamp = _parse_aware_timestamp(reference)
    deadline = _parse_aware_timestamp(position.get("scheduled_exit_at"))
    if deadline is not None and stamp is not None:
        return stamp >= deadline
    return legacy_close or (stamp is not None and str(position.get("date") or "") < stamp.date().isoformat())


def _record_missing_liquidation_book(position, stamp):
    if (position.get("policy_version") == "research-v1" and stamp is not None
            and position.get("provenance_status") == "VALIDATED_EVENT_QUOTES"):
        position["provenance_status"] = "GAP_AFFECTED"
        position["path_status"] = "INCOMPLETE_QUOTE_PATH"
        position.setdefault("unobserved_path_since", stamp.isoformat())


def _requires_expiry_reconciliation(position, stamp):
    try:
        expired = stamp is not None and stamp > expiry_close(position.get("exp"))
    except (ValueError, TypeError):
        position.update(freshness="STALE", exit_pending=True, manual_reconciliation_required=True,
                        staleReason="Missing or invalid contract expiry; verify the contract before closing.")
        return True
    if expired:
        position.update(freshness="STALE", exit_pending=True, manual_reconciliation_required=True, settlement_pending=True,
                        staleReason="Expired contract without an executable exit; reconcile against settlement.")
    return expired


def mark_open_positions_to_market(
    open_positions: list[dict[str, Any]],
    live_chains: dict[str, list[dict[str, Any]]],
    sl_rule: str = "NONE",
    tp_rule: str = "NONE",
    current_time_ist: str = "15:15 IST",
    auto_close_intraday_1515: bool = False,
    live_chain_timestamps: dict[str, datetime | str | None] | None = None,
    reference_timestamp: datetime | str | None = None,
    require_event_timestamps: bool = True,
    consumed_depth: dict | None = None,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Mark positions from fresh executable books; defer automated exits when any leg is unpriced."""
    still_open: list[dict[str, Any]] = []
    newly_closed: list[dict[str, Any]] = []

    used = {} if consumed_depth is None else consumed_depth
    marked = used.copy()
    for pos in copy.deepcopy(open_positions):
        if not is_valid_forward_record(pos):
            if _forward_record_session_date(pos) is not None:
                pos["freshness"] = "STALE"
                pos["integrity_status"] = "UNVERIFIED_RECORD"
                pos["manual_reconciliation_required"] = True
                pos["staleReason"] = (
                    "Forward record lacks a verifiable in-session trigger timestamp; "
                    "automatic marking and exit are withheld."
                )
                still_open.append(pos)
            continue
        sym = str(pos.get("sym") or "").upper()
        exp = str(pos.get("exp") or "")
        if not sym or not exp:
            pos["freshness"] = "STALE"
            pos["integrity_status"] = "UNVERIFIED_RECORD"
            pos["manual_reconciliation_required"] = True
            pos["staleReason"] = "Forward record lacks a symbol or expiry; automatic marking and exit are withheld."
            still_open.append(pos)
            continue
        stamp = _parse_aware_timestamp(reference_timestamp)
        if _requires_expiry_reconciliation(pos, stamp):
            still_open.append(pos)
            continue
        scheduled_exit = _is_due(pos, reference_timestamp, auto_close_intraday_1515)
        exit_was_pending = bool(pos.get("exit_pending"))
        deadline = _parse_aware_timestamp(pos.get("scheduled_exit_at"))
        # Captures arrive throughout the scheduled minute. A later minute cannot establish its book.
        missed_minute = deadline is not None and stamp is not None and stamp >= deadline + timedelta(minutes=1)
        if missed_minute and pos.get("policy_version") == "research-v1" and pos.get("provenance_status") == "VALIDATED_EVENT_QUOTES":
            pos.update(provenance_status="GAP_AFFECTED", path_status="INCOMPLETE_CAPTURE_PATH")
            pos.setdefault("unobserved_path_since", deadline.isoformat())
        position_lots = int(pos.get("lots", 1))
        units = recorded_units(pos)
        if units is None:
            pos.update(freshness="STALE", staleReason="Entry contract lot size unavailable",
                       manual_reconciliation_required=True)
            still_open.append(pos)
            continue
        if "lot_size" not in pos:
            pos.update(lot_size=units, lot_size_source=contract_units(sym, exp, pos.get("date") or pos.get("triggerTime"))[1])
        lot_qty = units * position_lots
        key = f"{sym}|{exp}"
        chain_rows = live_chains.get(key) or live_chains.get((sym, exp)) or []  # type: ignore
        strike_map = _build_strike_quote_map(chain_rows)
        timestamp = (live_chain_timestamps or {}).get(key)
        chain_fresh = bool(strike_map) and _quote_timestamp_is_fresh(timestamp, reference_timestamp)
        quote_reference = timestamp or reference_timestamp
        legs = pos.get("legs", [])
        all_legs_fresh = chain_fresh and bool(legs)
        exit_prices: list[float] = []
        if all_legs_fresh:
            for leg in legs:
                node = strike_map.get(int(leg["strike"]))
                qty = lot_qty * int(leg.get("mult", 1))
                px = _executable_quote(
                    node, leg["type"], int(leg["side"]), qty, True,
                    reference_timestamp=quote_reference,
                    require_event_timestamp=require_event_timestamps,
                )
                if not px:
                    all_legs_fresh = False
                    break
                exit_prices.append(px)
        claims = {}
        if all_legs_fresh and require_event_timestamps:
            claims = basket_depth_claims(pos["sym"], pos["exp"], legs, lot_qty, strike_map,
                                        True, reference_timestamp, marked)
            all_legs_fresh = claims is not None
            if all_legs_fresh:
                consume_depth(marked, claims)
        if all_legs_fresh:
            for leg, px in zip(legs, exit_prices):
                leg["curPx"] = round(px, 2)
                if require_event_timestamps:
                    node = strike_map[int(leg["strike"])]
                    leg["markQuoteAt"] = _parse_aware_timestamp(node["cQuoteTimestamp" if leg["type"] == "CE" else "pQuoteTimestamp"]).isoformat()

        pos["freshness"] = "FRESH" if all_legs_fresh else "STALE"
        if not all_legs_fresh:
            _record_missing_liquidation_book(pos, stamp)
            pos["staleReason"] = f"Missing live quote, stale quote, or non-executable book in snapshot for {key}"
            if scheduled_exit or pos.get("exit_pending"):
                pos["exit_pending"] = True
        else:
            pos.pop("staleReason", None)
            pos["integrity_status"] = "VALIDATED_FRESH_EXECUTABLE_MARK"

        if all_legs_fresh:
            gross = 0.0
            for leg in pos.get("legs", []):
                cur_px = float(leg["curPx"])
                e_px = float(leg["entryPx"])
                qty = lot_qty * int(leg.get("mult", 1))
                gross += (e_px - cur_px) * qty if int(leg["side"]) < 0 else (cur_px - e_px) * qty
            pos["grossMtm"] = round(gross, 2)
            pos["estCharges"] = compute_position_charges(pos.get("date", MIN_FORWARD_DATE), sym, pos["legs"], lots=position_lots, include_exit=True, lot_size=units,
                                                       exit_day=stamp.date().isoformat() if stamp else None)
            pos["netMtm"] = round(pos["grossMtm"] - pos["estCharges"], 2)
            pos["markedAt"] = current_time_ist
            pos["mark_at"] = stamp.isoformat() if stamp else None

        mtm_path = list(pos.get("mtmPath") or [])
        mtm_path.append({"t": current_time_ist, "gross": pos.get("grossMtm") if all_legs_fresh else None,
                         "at": stamp.isoformat() if stamp else None, "fresh": all_legs_fresh})
        if all_legs_fresh and require_event_timestamps:
            mtm_path[-1]["exit_prices"] = [leg["curPx"] for leg in legs]
            mtm_path[-1]["quote_times"] = [leg["markQuoteAt"] for leg in legs]
        pos["mtmPath"] = mtm_path

        cap = float(pos.get("capital", 28037))
        bounds = expiry_payoff(legs, lot_qty)
        pos.update(bounds)
        max_cr = pos["maxCredit"] = max(0.0, bounds["netPremium"])
        max_loss = bounds["maxLoss"]

        position_sl, position_tp = (("SL_50_MAXLOSS", "TP_50_30") if pos.get("policy_version") == "research-v1"
                                    else (sl_rule, tp_rule))
        sl_thresh, tp_thresh = exit_thresholds(pos["strat"], cap, max_cr, max_loss, position_sl, position_tp)

        close_reason = None
        if all_legs_fresh and (scheduled_exit or exit_was_pending):
            due_time = deadline.strftime("%H:%M") if deadline is not None else "15:15"
            close_reason = ("Prior-session scheduled exit" if pos.get("holding") == "positional" else "Auto-Close")
            close_reason += f" at {due_time} IST"
            if missed_minute or exit_was_pending:
                close_reason += " (delayed until fresh quote)"
        elif all_legs_fresh and sl_thresh is not None and pos["grossMtm"] <= sl_thresh:
            close_reason = f"Stop-Loss Hit ({position_sl})"
        elif all_legs_fresh and tp_thresh is not None and pos["grossMtm"] >= tp_thresh:
            close_reason = f"Target Hit ({position_tp})"

        if close_reason:
            consume_depth(used, claims)
            for l in pos["legs"]:
                l["exitPx"] = l.get("curPx", l["entryPx"])
                if l.get("markQuoteAt"):
                    l["exitQuoteAt"] = l["markQuoteAt"]
            s_day = pos.get("session_date") or pos.get("date") or MIN_FORWARD_DATE
            newly_closed.append({
                "id": pos["id"].replace("OPEN-", "FWD-"),
                "date": s_day,
                "session_date": s_day,
                "entryTime": pos.get("trigTime", "09:20 IST"),
                "triggerTime": pos.get("triggerTime", f"{s_day}T09:20:00+05:30"),
                "exitTime": current_time_ist,
                "exit_at": stamp.isoformat() if stamp else None,
                "exit_session_date": stamp.date().isoformat() if stamp else s_day,
                **{k:pos[k] for k in ("available_at", "policy_version", "holding", "scheduled_exit_at", "frontScope", "path_status", "unobserved_path_since", "entry_capture", "entry_capture_sha256") if k in pos},
                "sym": sym,
                "exp": exp,
                "kind": pos.get("kind", "Weekly"),
                "dte": pos.get("dte", 7),
                "strat": pos["strat"],
                "trigReason": pos.get("metrics", ""),
                "sig": pos.get("metrics", ""),
                "legsText": format_legs_summary(pos["legs"], mode="closed"),
                "legs": pos["legs"],
                "capital": cap,
                **{k: pos[k] for k in ("netPremiumPoints", "netPremium", "maxProfit", "breakEvens", "lots", "lot_size", "lot_size_source") if k in pos},
                "maxCredit": max_cr,
                "maxLoss": max_loss,
                "entryIv": pos.get("entryIv"),
                "entry_vrp_pp": pos.get("entry_vrp_pp"),
                "gross": pos["grossMtm"],
                "charges": pos["estCharges"],
                "net": pos["netMtm"],
                "integrity_status": pos.get("integrity_status"),
                "provenance_status": pos.get("provenance_status"),
                "exitReason": close_reason,
                "mtmPath": mtm_path,
            })
        else:
            still_open.append(pos)

    return still_open, newly_closed


def process_live_upstox_snapshot(
    payload: dict[str, Any],
    ledger: dict[str, Any] | None = None,
    now_ist: datetime | str | None = None,
    sl_rule: str = "NONE",
    tp_rule: str = "NONE",
    lots: int = 1,
    front_scope_only: bool = True,
    decision_receipts: list[dict] | None = None,
) -> dict[str, Any]:
    """Process a live Upstox snapshot through the strict Forward-Only Trigger Gate (>= 2026-11-11 & 09:15-15:30 IST)."""
    state = sanitize_forward_ledger(ledger)
    if not isinstance(payload, dict):
        return state
    if payload.get("status") != "complete":
        state["gate_blocked"] = True
        state["gate_message"] = "Snapshot is incomplete; no trigger or mark was processed."
        return state

    snap_ts = now_ist or payload.get("available_at") or payload.get("retrieved_at") or payload.get("timestamp") or payload.get("as_of")
    snap_dt = _parse_aware_timestamp(snap_ts)
    if snap_dt is None and isinstance(now_ist, datetime) and now_ist.tzinfo is None:
        snap_dt = now_ist.replace(tzinfo=IST_TZ)
    if snap_dt is None:
        state["gate_blocked"] = True
        state["gate_message"] = "Missing timezone-aware snapshot timestamp; no trigger or mark was processed."
        return state
    mkt = get_nse_market_status_ist(snap_dt)
    snapshot_day = str(payload.get("day") or payload.get("session_date") or mkt["isoDay"])[:10]

    # Strict Forward-Only Trigger Gate: never trigger on < 2026-11-11 or when market is closed
    if snapshot_day < MIN_FORWARD_DATE or snapshot_day != mkt["isoDay"] or not mkt["open"]:
        state["gate_blocked"] = True
        state["gate_message"] = (
            "Snapshot session date does not match its timestamp; no trigger or mark was processed."
            if snapshot_day != mkt["isoDay"] else ARMED_TOAST_MESSAGE
        )
        return state
    if payload.get("nfo_session_validated") is not True:
        state["gate_blocked"] = True
        state["gate_message"] = "NFO holiday/session status was not validated by the market-data collector."
        return state

    previous = _parse_aware_timestamp(state.get("updated_at"))
    if previous and snap_dt <= previous:
        # Idempotent replay preserves the caller's complete prior state.
        return copy.deepcopy(ledger) if ledger is not None else state
    raw_capture = _parse_aware_timestamp(payload.get("available_at") or payload.get("retrieved_at"))
    if raw_capture and raw_capture != snap_dt:
        state.update(gate_blocked=True, gate_message="Processing clock differs from captured report time.")
        return state

    state["gate_blocked"] = False
    state["gate_message"] = f"Live Forward Session Active ({snapshot_day} · {mkt['time_label']})"
    due = [strategy for strategy, rule in RULES.items() if rule.get("minute") == mkt["mins"]]
    receipts = {}
    if decision_receipts is not None and due:
        for sym in ("NIFTY", "BANKNIFTY"):
            receipts[sym] = {
                strategy: {"symbol": sym, "strategy": strategy, "expiry": None,
                           "outcome": "inputs_unavailable", "reason": "front_expiry_unavailable"}
                for strategy in due
            }
            decision_receipts.extend(receipts[sym].values())

    # Extract live option chains from payload.records or payload.chains
    live_chains: dict[str, list[dict[str, Any]]] = {}
    live_chain_timestamps: dict[str, datetime | str | None] = {}
    records = payload.get("records") or []
    for rec in records:
        if not isinstance(rec, dict):
            continue
        lbl = str(rec.get("label") or "")
        data = rec.get("data")
        if "|" in lbl and isinstance(data, list) and data:
            live_chains[lbl] = data
            live_chain_timestamps[lbl] = rec.get("retrieved_at") or rec.get("as_of") or rec.get("timestamp")

    if not live_chains and isinstance(payload.get("chains"), dict):
        for k_lbl, c_rows in payload["chains"].items():
            if "|" in str(k_lbl) and isinstance(c_rows, list) and c_rows:
                live_chains[str(k_lbl)] = c_rows
                live_chain_timestamps[str(k_lbl)] = (payload.get("chain_timestamps") or {}).get(str(k_lbl))

    if due:
        catalogue = (payload.get("catalogue") or {}).get("indices", {})
        listed_labels = {f"{symbol}|{expiry}" for symbol, scope in catalogue.items()
                         for expiry in scope.get("option_expiries", [])}
        listed_labels.update(live_chains)
        listed_labels.update(str(rec.get("label") or "") for rec in records if isinstance(rec, dict))
        front_expiries = {}
        for label in listed_labels:
            symbol, _, expiry = label.partition("|")
            if (symbol in ("NIFTY", "BANKNIFTY") and re.fullmatch(r"\d{4}-\d{2}-\d{2}", expiry)
                    and expiry >= snapshot_day and (symbol not in front_expiries or expiry < front_expiries[symbol])):
                front_expiries[symbol] = expiry
        for symbol, expiry in front_expiries.items():
            for row in receipts.get(symbol, {}).values():
                row.update(expiry=expiry, reason="front_chain_unavailable")

    if not live_chains:
        if snapshot_day >= MIN_FORWARD_DATE:
            for position in state["open_positions"]:
                _record_missing_liquidation_book(position, snap_dt)
                if _requires_expiry_reconciliation(position, snap_dt):
                    continue
                position["freshness"] = "STALE"
                position["staleReason"] = "No live option-chain record in this capture"
                if _is_due(position, snap_dt, mkt["mins"] >= 915):
                    position["exit_pending"] = True
            if any(p.get("exit_pending") for p in state["open_positions"]):
                state["status"] = "EXIT_PENDING_MISSING_QUOTES"
        state["intraday_mtm_series"] = [
            point for point in state.get("intraday_mtm_series", [])
            if not (
                str(point.get("session_date") or point.get("date") or "")[:10] == snapshot_day
                and str(point.get("t") or "") == mkt["hm"]
            )
        ]
        state["intraday_mtm_series"].append({
            "session_date": snapshot_day,
            "t": mkt["hm"],
            "time_ist": f"{mkt['hm']} IST",
            "gross_mtm": None,
            "net_mtm": None,
            "open_count": len(state["open_positions"]),
            "closed_count": len([
                trade for trade in state["closed_trades"]
                if str(trade.get("exit_session_date") or trade.get("session_date") or trade.get("date") or "")[:10] == snapshot_day
            ]),
            "integrity_status": "WITHHELD_NO_LIVE_OPTION_CHAIN",
        })
        state["updated_at"] = snap_dt.isoformat()
        return state

    # 1. Trigger new forward trades at >= 09:20 IST and < 15:15 IST
    existing_keys = {
        f"{p['sym']}|{p['exp']}|{p['strat']}"
        for p in state["open_positions"]
    } | {
        f"{t['sym']}|{t['exp']}|{t['strat']}"
        for t in state["closed_trades"]
        if str(t.get("session_date") or t.get("date") or "")[:10] == snapshot_day
    }

    reference_time = snap_dt
    used_depth = {key: quantity for key, quantity in state.get("consumed_book_depth", {}).items()
                  if _quote_timestamp_is_fresh(key.rsplit("|", 1)[-1], snap_dt)}
    state["consumed_book_depth"] = used_depth
    if due:
        for lbl, chain_rows in live_chains.items():
            sym, exp = lbl.split("|", 1)
            if exp != front_expiries.get(sym):
                continue
            rows = receipts.get(sym, {})
            chain_ts = live_chain_timestamps.get(lbl)
            chain_dt = _parse_aware_timestamp(chain_ts)
            if chain_dt is None or not _quote_timestamp_is_fresh(chain_ts, reference_time):
                for row in rows.values():
                    row["reason"] = "chain_quote_time_unavailable"
                continue
            chain_mkt = get_nse_market_status_ist(chain_dt)
            if chain_mkt["isoDay"] != snapshot_day or not chain_mkt["open"] or chain_mkt["mins"] != mkt["mins"]:
                for row in rows.values():
                    row["reason"] = "chain_outside_decision_minute"
                continue
            spot_val = float(chain_rows[0].get("underlying_spot_price") or 0.0)
            if not np.isfinite(spot_val) or spot_val <= 0:
                for row in rows.values():
                    row["reason"] = "spot_unavailable"
                continue
            metrics = payload.get("risk_metrics")
            symbol_metrics = metrics.get(sym, {}) if isinstance(metrics, dict) else {}
            if not isinstance(symbol_metrics, dict):
                symbol_metrics = {}
            hv10, hv30 = _risk_vol_metrics(payload, sym, snapshot_day)
            basis_timestamp = symbol_metrics.get("forward_basis_timestamp")
            basis_expiry = str(symbol_metrics.get("forward_basis_expiry") or "")[:10]
            basis_is_fresh = (
                basis_expiry == exp
                and _quote_timestamp_is_fresh(basis_timestamp, chain_ts)
            )
            forward_basis = symbol_metrics.get("forward_basis") if basis_is_fresh else None
            try:
                expiry_dt = expiry_close(exp)
                seconds_to_expiry = (expiry_dt - chain_dt).total_seconds()
                if seconds_to_expiry <= 0:
                    for row in rows.values():
                        row.update(outcome="expiry_ineligible", reason="contract_expired")
                    continue
                dte = int(np.ceil(seconds_to_expiry / 86400.0))
            except Exception:
                for row in rows.values():
                    row["reason"] = "expiry_clock_unavailable"
                continue
            eval_setups = evaluate_strategies_for_chain(
                symbol=sym,
                expiry=exp,
                spot=spot_val,
                chain_rows=chain_rows,
                hv10=hv10,
                hv30=hv30,
                dte=dte,
                lots=lots,
                date_str=snapshot_day,
                trig_time_str=chain_mkt["time_label"],
                forward_basis=forward_basis,
                quote_reference=chain_dt,
                decision_minute=mkt["mins"],
                calendar_dte=seconds_to_expiry / 86400.0,
                require_event_timestamps=True,
                decision_rows=rows,
                catalogue=payload.get("catalogue"),
            )
            quote_map = _build_strike_quote_map(chain_rows)
            for setup in eval_setups:
                s_key = f"{sym}|{exp}|{setup['strat']}"
                row = rows.get(setup["strat"])
                if row is not None and setup.get("triggered") and s_key in existing_keys:
                    row.update(outcome="position_exists", reason="position_already_recorded")
                if setup.get("triggered") and s_key not in existing_keys:
                    holding = RULES[setup["strat"]]["holding"]
                    deadline = scheduled_exit_at(snapshot_day, exp, holding)
                    if deadline <= snap_dt:
                        if row is not None:
                            row.update(outcome="entry_ineligible", reason="exit_deadline_elapsed")
                        continue
                    claims = basket_depth_claims(sym, exp, setup["legs"], setup["lot_size"] * lots,
                                                quote_map, False, snap_dt, used_depth)
                    if claims is None:
                        if row is not None:
                            row.update(outcome="inputs_unavailable", reason="basket_depth_or_time")
                        continue
                    consume_depth(used_depth, claims)
                    setup.update(triggerTime=snap_dt.isoformat(), available_at=snap_dt.isoformat(),
                                 policy_version="research-v1", holding=holding, scheduled_exit_at=deadline.isoformat())
                    setup["provenance_status"] = "VALIDATED_EVENT_QUOTES"
                    setup["frontScope"] = True
                    setup["mtmPath"] = []  # The first liquidation mark must cross the exit book.
                    state["open_positions"].append(setup)
                    if row is not None:
                        row.update(outcome="entered", reason="position_opened")
                    existing_keys.add(s_key)

    # 2. Mark open positions to market and close at 15:15 IST (or SL/TP hit)
    is_1515_close = mkt["mins"] >= 915
    still_open, newly_closed = mark_open_positions_to_market(
        state["open_positions"],
        live_chains,
        sl_rule=sl_rule,
        tp_rule=tp_rule,
        current_time_ist=f"{mkt['hm']} IST",
        auto_close_intraday_1515=is_1515_close,
        live_chain_timestamps=live_chain_timestamps,
        reference_timestamp=snap_dt,
        require_event_timestamps=True,
        consumed_depth=used_depth,
    )
    state["open_positions"] = still_open
    if newly_closed:
        state["closed_trades"] = newly_closed + state["closed_trades"]

    # 3. Record an aggregate MTM point only when every open position has a
    # fresh, executable mark.  Carrying a prior total forward would turn a
    # missing quote into a deceptively current P&L value.
    session_closed = [
        trade for trade in state["closed_trades"]
        if str(trade.get("exit_session_date") or trade.get("session_date") or trade.get("date") or "")[:10] == snapshot_day
    ]
    marks_withheld = any(not is_valid_forward_record(t) or t.get("provenance_status") == "GAP_AFFECTED"
                         for t in session_closed) or any(
        str(position.get("freshness") or "").upper() != "FRESH"
        or str(position.get("integrity_status") or "") == "UNVERIFIED_RECORD"
        or bool(position.get("manual_reconciliation_required"))
        or position.get("provenance_status") == "GAP_AFFECTED"
        for position in still_open
    )
    mtm_point: dict[str, Any] = {
        "session_date": snapshot_day,
        "t": mkt["hm"],
        "time_ist": f"{mkt['hm']} IST",
        "open_count": len(still_open),
        "closed_count": len(session_closed),
    }
    if marks_withheld:
        mtm_point.update({
            "gross_mtm": None,
            "net_mtm": None,
            "integrity_status": "WITHHELD_STALE_OR_UNVERIFIED_POSITION",
        })
    else:
        agg_gross = round(
            sum(float(p.get("grossMtm", 0.0)) for p in still_open)
            + sum(float(t.get("gross", 0.0)) for t in session_closed),
            2,
        )
        agg_net = round(
            sum(float(p.get("netMtm", 0.0)) for p in still_open)
            + sum(float(t.get("net", 0.0)) for t in session_closed),
            2,
        )
        mtm_point.update({
            "gross_mtm": agg_gross,
            "net_mtm": agg_net,
            "integrity_status": "VALIDATED_FRESH_EXECUTABLE_MARKS",
        })
    state["intraday_mtm_series"] = [
        point for point in state.get("intraday_mtm_series", [])
        if not (
            str(point.get("session_date") or point.get("date") or "")[:10] == snapshot_day
            and str(point.get("t") or "") == mkt["hm"]
        )
    ]
    state["intraday_mtm_series"].append(mtm_point)
    state["updated_at"] = snap_dt.isoformat()
    state["status"] = (
        "ACTIVE_LIVE_SESSION"
        if still_open
        else ("ENTRIES_RETIRED" if all(snapshot_day > rule["last_entry_day"] for rule in RULES.values() if "last_entry_day" in rule)
              else "SESSION_COMPLETED_1515_IST" if state["closed_trades"] else "ARMED_WAITING_FOR_NEXT_SESSION")
    )
    return state


def _scenario_sum(rows, key):
    values = [row.get(key) for row in rows]
    return None if any(value is None for value in values) else round(sum(values), 2)


def _peak_position_capital(open_rows, closed_rows):
    events = []
    for row in [*open_rows, *closed_rows]:
        start = _parse_aware_timestamp(row.get("triggerTime"))
        if start is None:
            return None
        events.append((start, row["simCapital"]))
    for row in closed_rows:
        end = _parse_aware_timestamp(row.get("simExitAt"))
        if end is None or end <= _parse_aware_timestamp(row["triggerTime"]):
            return None
        events.append((end, -row["simCapital"]))
    current = peak = 0.0
    for _, amount in sorted(events):  # Release closed capital before same-instant entries.
        current += amount
        peak = max(peak, current)
    return round(peak, 2)


def _closed_scenario_units(trade):
    units = recorded_units(trade)
    if units is None or "lot_size" in trade:
        return units
    # Older closed rows sometimes dropped the lot size selected at entry. A dated
    # master alone cannot establish which units produced that row's cash flows.
    legs = trade.get("legs") or []
    lots = positive_units(trade.get("lots", 1))
    if not legs or not lots:
        return None
    try:
        gross = sum((leg["exitPx"] - leg["entryPx"]) * leg["side"] * leg.get("mult", 1)
                    for leg in legs) * units * lots
        charges = compute_position_charges(trade["date"], trade["sym"], legs, lots=lots, lot_size=units,
                                           exit_day=trade.get("exit_session_date"))
        if (round(gross, 2) == trade["gross"] and charges == trade["charges"]
                and round(round(gross, 2) - charges, 2) == trade["net"]):
            return units
    except (KeyError, TypeError, ValueError, OverflowError):
        pass
    return None


def _scenario_metrics(open_rows, closed_rows, excluded):
    unknown_open = any(row.get("scenario_group") == "open" for row in excluded)
    unknown_closed = any(row.get("scenario_group") == "closed" for row in excluded)
    open_net = None if unknown_open else _scenario_sum(open_rows, "simNetMtm")
    open_fees = None if unknown_open else _scenario_sum(open_rows, "simCharges")
    closed_net = None if unknown_closed else _scenario_sum(closed_rows, "simNet")
    closed_fees = None if unknown_closed else _scenario_sum(closed_rows, "simCharges")
    gains = sum(max(0, row["simNet"]) for row in closed_rows)
    losses = sum(max(0, -row["simNet"]) for row in closed_rows)
    total = round(open_net + closed_net, 2) if open_net is not None and closed_net is not None else None
    peak = None if unknown_open or unknown_closed else _peak_position_capital(open_rows, closed_rows)
    roc = None
    if total is not None and peak:
        roc = round(100 * total / peak, 2)
    elif total == 0 and peak == 0 and not open_rows and not closed_rows:
        roc = 0.0
    win_rate = None
    if not unknown_closed:
        wins = sum(row["simNet"] > 0 for row in closed_rows)
        win_rate = round(100 * wins / len(closed_rows), 1) if closed_rows else 0.0
    return {
        "open_count": len(open_rows), "closed_count": len(closed_rows),
        "unverified_count": sum(row.get("scenario_group") in ("open", "closed") for row in excluded),
        "open_gross_mtm": None if unknown_open else _scenario_sum(open_rows, "simGrossMtm"),
        "open_charges": open_fees, "open_net_mtm": open_net,
        "closed_gross_pnl": None if unknown_closed else _scenario_sum(closed_rows, "simGross"),
        "closed_charges": closed_fees, "closed_net_pnl": closed_net,
        "active_capital": None if unknown_open else _scenario_sum(open_rows, "simCapital"),
        "peak_capital": peak, "total_net_pnl": total, "portfolio_roc_pct": roc,
        "win_rate_pct": win_rate, "profit_factor": round(gains / losses, 2) if losses and not unknown_closed else None,
        "total_charges": round(open_fees + closed_fees, 2) if open_fees is not None and closed_fees is not None else None,
    }


def simulate_forward_portfolio(
    ledger: dict[str, Any] | None = None,
    symbol: str = "ALL",
    expiry_scope: str = "FRONT",
    strategy: str = "ALL",
    lots: int = 1,
    sl_rule: str = "NONE",
    tp_rule: str = "NONE",
) -> dict[str, Any]:
    """Filter and simulate both Open Positions and Closed Forward Trades under selected rules & lots."""
    data = sanitize_forward_ledger(ledger)
    lots = max(1, int(lots))
    sym_filter = str(symbol).upper()
    strat_filter = str(strategy).upper()
    scope_filter = str(expiry_scope).upper()

    def selected(row):
        return ((sym_filter in ("ALL", "BOTH") or row.get("sym") == sym_filter)
                and (scope_filter != "FRONT" or row.get("frontScope") is True)
                and (strat_filter == "ALL" or row.get("strat") == strat_filter))

    open_list = []
    excluded_records = []
    for pos in data.get("open_positions", []):
        if not is_valid_forward_record(pos):
            excluded_records.append(dict(pos, scenario_group="open" if selected(pos) else None))
            continue
        if not selected(pos):
            continue
        p = copy.deepcopy(pos)
        units = recorded_units(p)
        if units is None:
            excluded_records.append(dict(p, scenario_group="open", scenario_status="Entry contract lot size unavailable"))
            continue
        scale = lots / p.get("lots", 1)
        p["simCapital"] = round(float(p["capital"]) * scale, 2)
        if (p.get("freshness") != "FRESH" or p.get("manual_reconciliation_required")
                or p.get("provenance_status") == "GAP_AFFECTED" or p.get("grossMtm") is None):
            p.update(simGrossMtm=None, simCharges=None, simNetMtm=None, simRocPct=None)
            open_list.append(p)
            continue
        p["simGrossMtm"] = round(float(p["grossMtm"]) * scale, 2)
        p["simCharges"] = compute_position_charges(p.get("date", MIN_FORWARD_DATE), p["sym"], p["legs"], lots=lots, include_exit=True, lot_size=units)
        p["simNetMtm"] = round(p["simGrossMtm"] - p["simCharges"], 2)
        p["simRocPct"] = round((p["simNetMtm"] / p["simCapital"]) * 100.0, 2) if p["simCapital"] > 0 else 0.0
        open_list.append(p)

    closed_list = []
    for tr in data.get("closed_trades", []):
        if not is_valid_forward_record(tr):
            excluded_records.append(dict(tr, scenario_group="closed" if selected(tr) else None))
            continue
        if not selected(tr):
            continue
        t = copy.deepcopy(tr)
        units = _closed_scenario_units(t)
        if units is None:
            excluded_records.append(dict(t, scenario_group="closed", scenario_status="Entry contract lot size unverified"))
            continue
        scale = lots / t.get("lots", 1)
        cap = float(t["capital"]) * scale
        bounds = expiry_payoff(t["legs"], units * lots)
        max_cr = max(0, bounds["netPremium"])
        max_loss = bounds["maxLoss"]
        chg = compute_position_charges(t.get("date", MIN_FORWARD_DATE), t["sym"], t["legs"], lots=lots, include_exit=True, lot_size=units, exit_day=t.get("exit_session_date"))

        sl_thresh, tp_thresh = exit_thresholds(t["strat"], cap, max_cr, max_loss, sl_rule, tp_rule)

        raw_gross = float(t["gross"]) * scale
        exit_time = t.get("exitTime", "15:15 IST")
        exit_at = t.get("exit_at")
        if not exit_at and t.get("exit_session_date") and t.get("exitTime"):
            clock = t["exitTime"].removesuffix(" IST")
            exit_at = f"{t['exit_session_date']}T{clock}+05:30"
        exit_reason = t.get("exitReason", "15:15 IST Auto-Close")

        if sl_thresh is not None or tp_thresh is not None:
            marks = t.get("mtmPath") or []
            supported = bool(marks) and lots <= int(t.get("lots", 1))
            for pt in marks if supported else []:
                # The initial ledger entry is an entry fill, not an exit book.
                if pt.get("fresh") is None and pt.get("gross") == 0 and pt is marks[0]:
                    continue
                prices, times = pt.get("exit_prices") or [], pt.get("quote_times") or []
                supported = (pt.get("fresh") is True and len(prices) == len(times) == len(t["legs"])
                             and all(isinstance(p, (int, float)) and np.isfinite(p) and p > 0 for p in prices)
                             and all(_parse_aware_timestamp(ts) is not None for ts in times))
                if not supported:
                    break
                exit_legs = [dict(leg, exitPx=px) for leg, px in zip(t["legs"], prices)]
                gross = sum((leg["exitPx"] - leg["entryPx"]) * leg["side"] * leg.get("mult", 1)
                            for leg in exit_legs) * units * lots
                stopped = sl_thresh is not None and gross <= sl_thresh
                targeted = tp_thresh is not None and gross >= tp_thresh
                if stopped or targeted:
                    raw_gross = round(gross, 2)
                    observed_at = _parse_aware_timestamp(pt.get("at"))
                    exit_mark_day = (observed_at or _parse_aware_timestamp(times[0])).date().isoformat()
                    chg = compute_position_charges(t["date"], t["sym"], exit_legs, lots=lots, lot_size=units, exit_day=exit_mark_day)
                    # Capital is released at the recorded observation, which can be later than the quote.
                    exit_at = observed_at.isoformat() if observed_at else None
                    exit_time = str(pt["t"]) if "IST" in str(pt["t"]) else f"{pt['t']} IST"
                    exit_reason = f"SL Hit ({sl_rule})" if stopped else f"Target Hit ({tp_rule})"
                    break
            if not supported:
                excluded_records.append(dict(t, scenario_group="closed", scenario_status="Historical executable exit path unavailable"))
                continue

        net_val = round(raw_gross - chg, 2)
        t["simCapital"] = round(cap, 2)
        t["simGross"] = round(raw_gross, 2)
        t["simCharges"] = round(chg, 2)
        t["simNet"] = net_val
        t["simExitAt"] = exit_at
        t["simExitTime"] = exit_time
        t["simExitReason"] = exit_reason
        t["simRocPct"] = round((net_val / cap) * 100.0, 2) if cap > 0 else 0.0
        closed_list.append(t)

    return {
        "status": data.get("status", "ARMED_WAITING_FOR_NEXT_SESSION"),
        "inception_date": data.get("inception_date", MIN_FORWARD_DATE),
        "min_trigger_date": data.get("min_trigger_date", MIN_FORWARD_DATE),
        "open_positions": open_list,
        "closed_trades": closed_list,
        "unverified_records": excluded_records,
        "summary": {
            "open_expiries": len({f"{x['sym']}|{x['exp']}" for x in open_list}),
            **_scenario_metrics(open_list, closed_list, excluded_records),
        },
    }




mark_open_positions_from_snapshot = mark_open_positions_to_market


def evaluate_forward_test_scorecard(
    ledger: dict[str, Any] | None = None,
    index_filter: str = "ALL",
    expiry_scope: str = "FRONT",
    strategy_filter: str = "ALL",
    lots: int = 1,
    sl_rule: str = "NONE",
    tp_rule: str = "NONE",
) -> dict[str, Any]:
    """Compute summary metrics and 6-strategy scorecard from the forward test ledger."""
    sim = simulate_forward_portfolio(
        ledger=ledger,
        symbol=index_filter,
        expiry_scope=expiry_scope,
        strategy=strategy_filter,
        lots=lots,
        sl_rule=sl_rule,
        tp_rule=tp_rule,
    )
    out = dict(sim["summary"])
    lots_mult = max(1, int(lots))
    scorecard = []
    for sc in ("S1", "S2", "S3", "S4", "S5", "S6"):
        o_sub = [p for p in sim["open_positions"] if p["strat"] == sc]
        c_sub = [t for t in sim["closed_trades"] if t["strat"] == sc]
        excluded = [row for row in sim["unverified_records"] if row.get("strat") == sc]
        metrics = _scenario_metrics(o_sub, c_sub, excluded)
        sym_cap = STRATEGY_CAPITAL_PER_LOT.get(str(index_filter).upper(), STRATEGY_CAPITAL_PER_LOT["NIFTY"])
        unit_cap = sym_cap[sc] * lots_mult
        status = "ARMED · 11 NOV 09:20 IST" if not o_sub and not c_sub else "ACTIVE · LIVE"
        if metrics["unverified_count"]:
            status = "INCOMPLETE · UNVERIFIED RECORDS"
        scorecard.append({
            "strategy": sc,
            "name": STRATEGY_NAMES[sc],
            **{key: metrics[key] for key in ("open_count", "closed_count", "unverified_count", "open_net_mtm",
                                            "closed_gross_pnl", "closed_charges", "closed_net_pnl",
                                            "total_net_pnl", "peak_capital")},
            "unit_capital": unit_cap,
            "roc_pct": metrics["portfolio_roc_pct"],
            "status": status,
        })
    out["scorecard"] = scorecard
    return out
