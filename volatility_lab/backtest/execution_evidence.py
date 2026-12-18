"""Independently tie newly recorded paper prices to the archived option books."""

from math import isfinite
from volatility_lab.backtest.contract_units import contract_units, recorded_units
from volatility_lab.core.option_book import book_issue

from volatility_lab.backtest.forward_test import (
    _parse_aware_timestamp, _quote_timestamp_is_fresh, compute_position_charges,
)


class ExecutionEvidenceError(RuntimeError):
    """Publication must stop if a paper execution cannot be reproduced from the archive."""


def _number(value):
    if isinstance(value, bool):
        raise ValueError("Invalid book number")
    parsed = float(value)
    if not isfinite(parsed):
        raise ValueError("Invalid book number")
    return parsed


def _book(row, kind):
    if kind not in ("CE", "PE"):
        raise ExecutionEvidenceError("Unknown option type in paper execution")
    if "call_options" in row or "put_options" in row:
        market = row["call_options" if kind == "CE" else "put_options"]["market_data"]
        fields = ("bid_price", "ask_price", "bid_qty", "ask_qty")
        stamps = ("quote_timestamp", "feed_timestamp", "currentTs", "ts")
    else:
        prefix = "c" if kind == "CE" else "p"
        market = row
        fields = tuple(prefix + suffix for suffix in ("Bid", "Ask", "BidQty", "AskQty"))
        stamps = (prefix + "QuoteTimestamp", prefix + "_quote_timestamp")
    quote_at = next((market[key] for key in stamps if market.get(key) is not None), None)
    return *(_number(market[key]) for key in fields), _parse_aware_timestamp(quote_at)


def verify_execution_evidence(report, trade, endpoint, *, used_depth=None):
    """Verify a new entry or exit directly against its underlying, expiry, strike and option side."""
    if endpoint not in ("entry", "exit"):
        raise ValueError("Unknown execution endpoint")
    try:
        available = _parse_aware_timestamp(report.get("available_at") or report["retrieved_at"])
        observed = _parse_aware_timestamp(trade["triggerTime" if endpoint == "entry" else "exit_at"])
        symbol, expiry = trade["sym"], trade["exp"]
        records = [r for r in report["records"] if r["label"] == f"{symbol}|{expiry}"]
        if available is None or observed != available or len(records) != 1:
            raise ExecutionEvidenceError("Paper execution does not match the captured contract and time")
        chain = records[0]
        chain_at = _parse_aware_timestamp(chain["retrieved_at"])
        if not _quote_timestamp_is_fresh(chain_at, observed):
            raise ExecutionEvidenceError("Paper execution chain was unavailable or stale at the recorded endpoint")
        lots = _number(trade["lots"])
        if not lots.is_integer() or lots <= 0 or not trade["legs"]:
            raise ExecutionEvidenceError("Paper execution lacks a valid lot count or legs")
        units = recorded_units(trade)
        if endpoint == "entry":
            expected, _ = contract_units(symbol, expiry, observed.date(), report.get("catalogue"))
            if expected is None or units != expected:
                raise ExecutionEvidenceError("Entry lot size differs from archived contract master")
        if not units:
            raise ExecutionEvidenceError("Entry contract lot size unavailable")
        gross = 0.0
        consumed = {}
        quote_times = []
        for leg in trade["legs"]:
            strike = _number(leg["strike"])
            if not strike.is_integer() or strike <= 0:
                raise ExecutionEvidenceError("Invalid index option strike")
            matches = [row for row in chain["data"] if row.get("expiry") == expiry
                       and _number(row["strike_price"]) == _number(leg["strike"])]
            if len(matches) != 1:
                raise ExecutionEvidenceError("Paper execution has no unique matching option strike")
            bid, ask, bid_qty, ask_qty, stamp = _book(matches[0], leg["type"])
            side, mult = _number(leg["side"]), _number(leg.get("mult", 1))
            if side not in (-1, 1) or mult <= 0 or not mult.is_integer():
                raise ExecutionEvidenceError("Paper execution has invalid contract quantities")
            if not bid_qty.is_integer() or not ask_qty.is_integer() or book_issue(bid, ask, bid_qty, ask_qty):
                raise ExecutionEvidenceError("Paper execution lacks an uncrossed two-sided archive book")
            price, size = (ask, ask_qty) if (side == 1) == (endpoint == "entry") else (bid, bid_qty)
            quantity = int(lots * units * mult)
            if stamp is None:
                raise ExecutionEvidenceError("Missing quote event time")
            book_side = "Ask" if (side == 1) == (endpoint == "entry") else "Bid"
            book_key = f"{symbol}|{expiry}|{int(strike)}|{leg['type']}|{book_side}|{stamp.isoformat()}"
            consumed[book_key] = consumed.get(book_key, 0) + quantity
            prior = _number((used_depth or {}).get(book_key, 0))
            if not prior.is_integer() or prior < 0 or size < consumed[book_key] + prior:
                raise ExecutionEvidenceError("Insufficient displayed quantity for recorded paper execution")
            if round(price, 2) != _number(leg[endpoint + "Px"]):
                raise ExecutionEvidenceError("Paper execution price differs from the archived side of book")
            if (not _quote_timestamp_is_fresh(stamp, observed) or not _quote_timestamp_is_fresh(stamp, chain_at)
                    or _parse_aware_timestamp(leg[endpoint + "QuoteAt"]) != stamp):
                raise ExecutionEvidenceError("Paper execution quote time differs from its fresh archive book")
            quote_times.append(stamp)
            if endpoint == "exit":
                gross += side * quantity * (round(price, 2) - _number(leg["entryPx"]))
        if (max(quote_times) - min(quote_times)).total_seconds() > 2:
            raise ExecutionEvidenceError("Basket quote events exceed the allowed time difference")
        if endpoint == "exit":
            entry = _parse_aware_timestamp(trade["triggerTime"])
            if (entry is None or entry > observed or trade["session_date"] != entry.date().isoformat()
                    or trade["exit_session_date"] != observed.date().isoformat()):
                raise ExecutionEvidenceError("Paper close has inconsistent entry or exit dates")
            fees = compute_position_charges(trade["session_date"], symbol, trade["legs"], lots=int(lots),
                                            include_exit=True, lot_size=units, exit_day=trade["exit_session_date"])
            gross = round(gross, 2)
            if any(_number(trade[key]) != value for key, value in (
                ("gross", gross), ("charges", fees), ("net", round(gross - fees, 2))
            )):
                raise ExecutionEvidenceError("Paper close amounts differ from book prices, quantities or dated fees")
        if used_depth is not None:
            for key, quantity in consumed.items():
                used_depth[key] = used_depth.get(key, 0) + quantity
    except (AttributeError, KeyError, TypeError, ValueError, OverflowError, OSError) as exc:
        raise ExecutionEvidenceError("Incomplete archive evidence for paper execution") from exc


def verify_round_trip(entry_report, exit_report, trade, *, used_depth):
    """Audit one closed paper position. Commit displayed depth only after both books reconcile."""
    pending = dict(used_depth)
    verify_execution_evidence(entry_report, trade, "entry", used_depth=pending)
    verify_execution_evidence(exit_report, trade, "exit", used_depth=pending)
    if _parse_aware_timestamp(trade["triggerTime"]) >= _parse_aware_timestamp(trade["exit_at"]):
        raise ExecutionEvidenceError("Exit must follow the entry")
    for leg in trade["legs"]:
        if _parse_aware_timestamp(leg["entryQuoteAt"]) >= _parse_aware_timestamp(leg["exitQuoteAt"]):
            raise ExecutionEvidenceError("Exit requires a later quote event")
    used_depth.update(pending)
