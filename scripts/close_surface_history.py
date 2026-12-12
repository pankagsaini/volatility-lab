"""Retrospective comparisons of observed front ATM IV and same-expiry close forecasts."""

from collections import defaultdict
from datetime import datetime, timedelta
from hashlib import sha256

from scripts.publish_snapshot_history import average, pair
from volatility_lab.core.market_calendar import CALENDAR_REVISION, CalendarHorizonError, IST, research_session, session_window
from volatility_lab.forecasting.expiry_forecast import VERSION, TERM_VERSION, expiry_forecast, term_structure_forecast
from volatility_lab.forecasting.forecast import GARCH_BOUNDARY
from volatility_lab.pricing.pricing_policy import number, timestamp
from volatility_lab.research.surface_norms import close_forecast_norms
from volatility_lab.storage.close_forecasts import close_quote
from volatility_lab.storage.unified_history import LIVE_SPEC, _center


def close_observation(report, symbol, origin, *, front_at_close=False):
    day = origin.date().isoformat()
    cat = report.get("catalogue", {})
    if (
        report.get("day") != day
        or cat.get("day") != day
        or report.get("provider") != "Upstox"
        or (report.get("status") != "complete" and not (report.get("feed") == "index-pilot" and report.get("status") == "partial"))
        or report.get("mode") != "snapshot"
    ):
        return None
    cycle, step, underlying = LIVE_SPEC[symbol]
    segment = underlying.split("_")[0] + "_FO|"
    listing = cat.get("indices", {}).get(symbol, {})
    monthly = {
        f["expiry"] for f in listing.get("futures", []) if str(f.get("instrument_key", "")).startswith(segment)
    }
    if listing.get("contracts"):
        monthly = {e for e, spec in listing["contracts"].items() if spec.get("weekly") is False}
    listed = sorted(e for e in listing.get("option_expiries", []) if e > day and (cycle == "WEEK" or e in monthly))
    try:
        cutoff = day if front_at_close else research_session(origin).isoformat()
    except CalendarHorizonError:
        return None
    expiry = next((e for e in listed if e > cutoff), None)
    if expiry is None:
        return None
    records = report["records"]
    chains = [r for r in records if r["label"] == f"{symbol}|{expiry}"]
    books = [r for r in records if r["label"] == "quotes"]
    if len(chains) != 1 or len(books) != 1:
        return None
    chain = chains[0]
    index_quotes = [q for q in books[0]["data"].values() if q.get("instrument_token") == underlying]
    if len(index_quotes) != 1:
        return None
    feed = timestamp(index_quotes[0].get("timestamp")) or timestamp(index_quotes[0].get("last_trade_time"))
    quote_receipt = timestamp(books[0]["retrieved_at"])
    observed = timestamp(chain.get("chain_retrieved_at") or chain["retrieved_at"])
    received = timestamp(chain["retrieved_at"])
    completed = timestamp(report["retrieved_at"])
    available = timestamp(report.get("available_at", report["retrieved_at"]))
    end = origin + timedelta(minutes=1)
    if (
        not all((feed, quote_receipt, observed, received, completed, available))
        or not origin <= feed <= quote_receipt < end
        or not origin <= observed <= received < end
        or max(received, quote_receipt) > completed
        or available < completed
    ):
        return None
    strikes = chain["data"]
    if not strikes or any(r.get("expiry") != expiry or r.get("underlying_key") != underlying for r in strikes):
        return None
    spots = {r.get("underlying_spot_price") for r in strikes}
    if len(spots) != 1:
        return None
    center = _center(spots.pop(), step)
    atms = [r for r in strikes if center is not None and r.get("strike_price") == center]
    if len(atms) != 1:
        return None
    atm = atms[0]
    keys = {(atm.get(side) or {}).get("instrument_key") for side in ("call_options", "put_options")}
    if len(keys) != 2 or not all(str(k).startswith(segment) for k in keys):
        return None
    row = {
        "Instrument": symbol,
        "front_after_session": expiry == listed[0],
        "Config": "front_paired_atm_" + cycle,
        "Expiry": expiry,
        "ATM strike": center,
        "Source": "Upstox supplied Greeks",
        "Capture source": "Google Drive",
        "IV": average(pair(atm)),
        "As of": feed.isoformat(),
        "Retrieved at": observed.isoformat(),
        "Index quote received at": quote_receipt.isoformat(),
        "Exchange close": origin.isoformat(),
        "AvailableAt": available.isoformat(),
        "available_at": available.isoformat(),
    }
    return row if close_quote(row, origin) else None


def front_close_mark(report, symbol, origin, rolled):
    """Record the nearest unexpired contract at the close, including the eve of expiry."""
    row = rolled if rolled and rolled["front_after_session"] else close_observation(report, symbol, origin, front_at_close=True)
    if row:
        return {"date": origin.date().isoformat(), "quote_at": row["As of"], "available_at": row["AvailableAt"],
                "chain_at": row["Retrieved at"], "expiry": row["Expiry"], "atm_iv_pct": row["IV"]}


def _reusable_fit(old, model, row, origin, now):
    saved = old.get("models", {}).get(model)
    if not isinstance(saved, dict):
        return False
    available = timestamp(saved.get("available_at"))
    value = number(saved.get("forecast_pct"))
    return (saved.get("version") == (VERSION if model == "GARCH" else TERM_VERSION)
            and old.get("training_sha256") == row["training_sha256"]
            and timestamp(saved.get("origin")) == origin
            and available is not None and max(origin, timestamp(row["AvailableAt"])) <= available <= now
            and value is not None and value > 0)


def reconstruct_close_history(observations, frames, *, clock=None, previous=None, training_limit=None):
    """The model input ends on the observed session. Availability starts after the fit completes."""
    clock = clock or (lambda: datetime.now(IST))
    fitted = defaultdict(list)
    cached = {(s, r["date"], r["expiry"]): r for s, history in (previous or {}).items()
              if history.get("calendar_revision") == CALENDAR_REVISION
              for r in history.get("history", [])}
    for symbol, observation in observations:
        day = timestamp(observation["As of"]).astimezone(IST).date()
        origin = session_window(day)[1]
        frame = frames[symbol]
        training = frame.loc[frame.Date <= day.isoformat()]
        if training.empty or str(training.Date.iloc[-1]) != day.isoformat():
            continue
        row = dict(observation)
        # Reusing a fit must never change how much training data the publisher supplies.
        if training_limit is not None:
            training = training.tail(training_limit)
        row["training_sha256"] = sha256(training.to_csv(index=False, lineterminator="\n").encode()).hexdigest()
        old = cached.get((symbol, day.isoformat(), row["Expiry"]), {})
        for model, fit in (("GARCH", expiry_forecast), ("EGARCH", term_structure_forecast)):
            if row.get("Exchange close") and timestamp(row["Exchange close"]) != origin:
                continue  # Keep the observed IV when the model calendar has a different close.
            if old and _reusable_fit(old, model, row, origin, clock()):
                saved = old["models"][model]
                row.update({model + " expiry RV": saved["forecast_pct"], model + " expiry": row["Expiry"],
                            model + " as of": saved["origin"], model + " training through": day.isoformat(),
                            model + " version": saved["version"], model + " available at": saved["available_at"]})
                continue
            try:
                result = fit(training, row["Expiry"], origin)
            except (ValueError, RuntimeError, FloatingPointError):
                continue
            if model == "GARCH" and result.get("GARCH status") == GARCH_BOUNDARY:
                row["GARCH status"] = GARCH_BOUNDARY
                continue
            value = number(result.get(model + " expiry RV"))
            if (
                value is None
                or value <= 0
                or result.get("Expiry") != row["Expiry"]
                or result.get("Training through") != day.isoformat()
                or timestamp(result.get("Forecast as of") or result.get("As of")) != origin
            ):
                continue
            released = clock()
            if released < max(origin, timestamp(row["AvailableAt"])):
                raise ValueError("Close reconstruction predates its input")
            row.update(
                {
                    model + " expiry RV": value,
                    model + " expiry": row["Expiry"],
                    model + " as of": origin.isoformat(),
                    model + " training through": day.isoformat(),
                    model + " version": result["Version"],
                    model + " available at": released.isoformat(),
                }
            )
        fitted[symbol].append(row)
    result = {}
    for symbol, rows in fitted.items():
        latest = max(rows, key=lambda r: timestamp(r["As of"]))
        now = clock()
        norms = close_forecast_norms(rows, latest, now)
        result[symbol] = {
            "basis": "reconstructed_at_publication",
            "calendar_revision": CALENDAR_REVISION,
            "calculated_at": now.isoformat(),
            "observed_at": latest["Retrieved at"],
            "expiry": latest["Expiry"],
            "atm_iv_pct": latest["IV"],
            "observations": len(rows),
            "norms": norms,
            "history": [
                {
                    "date": timestamp(r["As of"]).astimezone(IST).date().isoformat(),
                    "expiry": r["Expiry"],
                    "strike": r["ATM strike"],
                    "atm_iv_pct": r["IV"],
                    "quote_at": r["As of"],
                    "chain_at": r["Retrieved at"],
                    "archive_available_at": r["AvailableAt"],
                    "training_sha256": r["training_sha256"],
                    **({"garch_status": r["GARCH status"]} if r.get("GARCH status") == GARCH_BOUNDARY else {}),
                    "models": {
                        m: {
                            "forecast_pct": r[m + " expiry RV"],
                            "origin": r[m + " as of"],
                            "available_at": r[m + " available at"],
                            "version": r[m + " version"],
                        }
                        for m in ("GARCH", "EGARCH")
                        if m + " expiry RV" in r
                    },
                }
                for r in sorted(rows, key=lambda r: timestamp(r["As of"]))
            ],
            "model_versions": {m: latest.get(m + " version") for m in ("GARCH", "EGARCH")},
        }
    return result
