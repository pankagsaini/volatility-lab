"""Build the dated options desk fallback from original, complete Upstox chain captures."""
import argparse
from datetime import datetime, timedelta, timezone
import gzip
import json
import math
from pathlib import Path
import re
import sys

IST = timezone(timedelta(hours=5, minutes=30))
SOURCE = "Upstox option_greeks.iv"
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from volatility_lab.core.market_calendar import CalendarHorizonError, expiry_close, research_session, session_window
from volatility_lab.pricing.pricing_policy import book, timestamp as event_time
from volatility_lab.ingestion.google_archive_sync import validate_report
from scripts.snapshot_membership import _primary_cutoff, dated_nfo_period


def timestamp(value):
    return datetime.fromisoformat(value.replace("Z", "+00:00"))


def snapshot(path):
    with gzip.open(path, "rt", encoding="utf-8") as reader:
        payload = json.load(reader)
    payload = validate_report(payload, historical=True)
    if payload["mode"] != "snapshot":
        raise ValueError(f"Invalid archive {path.name}")
    return payload


def pair(row):
    return [((row.get(side) or {}).get("option_greeks") or {}).get("iv")
            for side in ("call_options", "put_options")]


def average(values):
    return (sum(values) / len(values) if values and
            all(type(x) in (int, float) and math.isfinite(x) and x > 0 for x in values) else None)


def capture_period(raw, mark_at):
    if raw.get("nfo_window") is not None:
        return dated_nfo_period(raw, mark_at)
    try:
        return session_window(mark_at)
    except CalendarHorizonError:
        return None


def anchor_point(row, rec, raw, path, *, lot=1):
    books = [(row.get(side) or {}).get("market_data") or {} for side in ("call_options", "put_options")]
    mark_at = timestamp(raw["retrieved_at"])
    receipt = timestamp(rec["retrieved_at"])
    window = capture_period(raw, mark_at)
    validated = [book(b, mark_at) for b in books]
    valid_pair = (window is not None and type(lot) is int and lot > 0
                  and all(all(type(b.get(k)) in (int, float) and b[k] >= lot for k in ("bid_qty","ask_qty"))
                          for b in books)
                  and window[0] <= receipt <= mark_at < window[1]
                  and all(b and window[0] <= b["timestamp"] <= receipt for b in validated)
                  and abs((validated[0]["timestamp"]-validated[1]["timestamp"]).total_seconds()) <= 30)
    return {"t": mark_at.astimezone(IST).strftime("%H:%M"), "atm": row["strike_price"], "expiry": row["expiry"],
            "snapshotId": rec.get("chain_retrieved_at", rec["retrieved_at"]), "markAt": raw["retrieved_at"],
            "iv": average(pair(row)), "ivSource": SOURCE, "archiveFile": path.name,
            "markSource": "paired_book_mid" if valid_pair else None, "cQuoteAt": books[0].get("quote_timestamp"),
            "pQuoteAt": books[1].get("quote_timestamp"),
            "strad": sum(b['mid'] for b in validated) if valid_pair else None}


def build(archive, day):
    from scripts.reconcile_snapshots import centre_row, recorded_atm
    paths = sorted(archive.glob(f"{day}_snapshot_*_complete.json.gz"))
    html = (ROOT / "docs/index.html").read_text("utf-8")
    history = json.loads(re.search(r"var REAL_HISTORICAL_1Y = (.*);", html)[1])
    tracks = {}
    catalog = {"NIFTY": [], "BANKNIFTY": []}
    for path in paths:
        raw = snapshot(path)
        if raw.get("nfo_session_validated") is not True or raw.get("day") != day:
            continue
        mark_at = timestamp(raw["retrieved_at"])
        window = capture_period(raw, mark_at)
        if not window or not window[0] <= mark_at < window[1]+timedelta(minutes=1):
            continue
        for rec in raw["records"]:
            if not re.fullmatch(r"(NIFTY|BANKNIFTY)\|\d{4}-\d{2}-\d{2}", rec["label"]):
                continue
            symbol, expiry = rec["label"].split("|")
            received = timestamp(rec["retrieved_at"])
            greeks_at = timestamp(rec.get("chain_retrieved_at", rec["retrieved_at"]))
            if not window[0] <= greeks_at <= received <= mark_at or (mark_at-greeks_at).total_seconds() > 120:
                continue
            try:
                end = _primary_cutoff(raw, day) if expiry == day else expiry_close(expiry)
            except CalendarHorizonError:
                end = None  # Retain unmodelled broker observations beyond the sourced calendar.
            if expiry < day or (expiry == day and (end is None or mark_at >= end)):
                continue
            rows = rec["data"]
            atm = centre_row(symbol, expiry, rows)
            # Preserve a genuine single leg, but require verified identities
            # before publishing an ATM average or a paired straddle.
            if all(atm.get(s) for s in ("call_options", "put_options")) and recorded_atm(symbol, expiry, rows) is None:
                raise ValueError("Invalid ATM contract pair")
            spot = atm["underlying_spot_price"]
            if expiry == day:
                strike, points = tracks.setdefault(rec["label"], (atm["strike_price"], []))
                anchor = next((r for r in rows if r["strike_price"] == strike), None)
                if anchor:
                    points.append(anchor_point(anchor, rec, raw, path))
            if path != paths[-1]:
                continue
            risk = (raw.get("risk_metrics") or {}).get(symbol, {})
            quotes = next(r for r in raw["records"] if r["label"] == "quotes")
            quote_receipt = timestamp(quotes["retrieved_at"])
            by_key = {}
            for q in quotes["data"].values():
                event = event_time(q.get("timestamp"))
                if (event and window[0] <= event <= quote_receipt <= mark_at and (mark_at-event).total_seconds() <= 120
                        and q.get("instrument_token")):
                    by_key[q["instrument_token"]] = q
            future = next((f for f in raw["catalogue"]["indices"][symbol]["futures"] if f["expiry"] == expiry), {})
            chain = []
            for row in rows:
                node = {"k": row["strike_price"]}
                for side, prefix, name in (("call_options","c","Call"), ("put_options","p","Put")):
                    leg = row.get(side) or {}
                    greeks = leg.get("option_greeks") or {}
                    market = leg.get("market_data") or {}
                    node["u"+name+"Iv"] = node[prefix+"Iv"] = greeks.get("iv")
                    node["u"+name+"Delta"] = node[prefix+"Delta"] = greeks.get("delta")
                    node[prefix+"Ltp"] = market.get("ltp")
                    oi = market.get("oi")
                    node[prefix+"Oi"] = oi / 1000 if oi is not None else None
                node["mktIv"] = node["pIv"] if node["k"] < spot else node["cIv"]
                chain.append(node)
            calls = sum(n["cOi"] or 0 for n in chain)
            meta = raw["catalogue"]["indices"][symbol]
            lot = (meta.get("option_lot_sizes") or {}).get(expiry)
            if lot is None:
                lot = ((meta.get("contracts") or {}).get(expiry) or {}).get("lot_size")
            straddle = anchor_point(atm, rec, raw, path, lot=lot)["strad"]
            opt = {"expiry": expiry, "kind": "Monthly" if future else "Weekly", "sessionDate": day,
                   "dte": (end-mark_at).total_seconds()/86400 if end else None, "spot": spot, "atm": atm["strike_price"],
                   "chain": chain, "brokerAtmIv": average(pair(atm)),
                   "iv": average(pair(atm)), "ivSource": SOURCE, "pricingModel": "Captured Upstox IV",
                   "cIv": pair(atm)[0], "pIv": pair(atm)[1], "upstoxCallIv": pair(atm)[0], "upstoxPutIv": pair(atm)[1],
                   "strad": straddle,
                   "fut": by_key.get(future.get("instrument_key"), {}).get("last_price"), "syn": None,
                   "vix": by_key.get("NSE_INDEX|India VIX", {}).get("last_price"), "ivPct": None,
                   "pcr": sum(n["pOi"] or 0 for n in chain)/calls if calls else None,
                   "riskAsOf": risk.get("as_of"), **{k:risk.get(k) for k in ("hv10","hv20","hv30","ewma")},
                   "ivCapturedAt": rec.get("chain_retrieved_at", rec["retrieved_at"]), "archiveFile": path.name}
            if expiry == day:
                opt.update(straddleStrike=strike, intraday=points)
            catalog[symbol].append(opt)
    if not all(catalog.values()):
        raise ValueError("Latest archive lacks validated broker chains")
    try:
        desk_day = research_session(timestamp(raw["retrieved_at"])).isoformat()
    except CalendarHorizonError:
        desk_day = None
    for sym, items in catalog.items():
        items.sort(key=lambda x: x["expiry"])
        listed = raw["catalogue"]["indices"][sym]["option_expiries"]
        expected = min((d for d in listed if desk_day and d > desk_day), default=None)
        front = next((i for i in items if i["expiry"] == expected), None)
        # The day may have an underlying close recorded by a separate historical source.
        if front:
            old = next((r for r in history[sym] if r["d"] == day), {})
            point = {"d":day, "l":timestamp(day).strftime("%d %b"), "c":old.get("c"),
                     "iv":front["iv"], "ivSource":SOURCE, "atm":front["atm"], "expiry":front["expiry"],
                     "snapshotId":front["ivCapturedAt"], "archiveFile":front["archiveFile"],
                     **{k:front[v] for k,v in (("h10","hv10"),("h20","hv20"),("h30","hv30"),("ew","ewma"))}}
            if old.get("hvCloseDate") == day:
                point.update({key: old[key] for key in ("c", "h10", "h20", "h30", "hvCloseDate")})
            if "closingEstimate" in old:
                point["closingEstimate"] = old["closingEstimate"]
            history[sym] = sorted([r for r in history[sym] if r["d"] != day]+[point], key=lambda r:r["d"])
        # On expiry day use the nearest later listed expiry in the very same original capture.
        for point in history[sym]:
            if point.get("expiry") != point["d"] or not point.get("archiveFile"):
                continue
            source = snapshot(archive / point["archiveFile"])
            eligible = sorted((r for r in source["records"] if r["label"].startswith(sym+"|")
                               and r["label"].split("|")[1] > point["d"]), key=lambda r:r["label"])
            if not eligible:
                point["iv"] = None
                continue
            rec = eligible[0]
            atm = recorded_atm(sym, rec["label"].split("|")[1], rec["data"])
            if atm is None:
                point["iv"] = None
                continue
            point.update(iv=average(pair(atm)), atm=atm["strike_price"], expiry=atm["expiry"],
                         snapshotId=rec.get("chain_retrieved_at", rec["retrieved_at"]))
    for var, value in (("REAL_HISTORICAL_1Y",history),("marketCatalog",catalog)):
        line = "var "+var+" = "+json.dumps(value, separators=(",",":"), allow_nan=False)+";"
        html = re.sub(r"var "+var+r" = .*;", lambda _: line, html, count=1)
    for var, value in (("lastSyncedRetrievedAt",raw["retrieved_at"]),("latestSnapshotDay",day),
                       ("latestAsOfLabel",timestamp(raw["retrieved_at"]).astimezone(IST).strftime("%d %b %H:%M IST"))):
        html = re.sub("var "+var+r" = '[^']*';", "var "+var+" = '"+value+"';", html, count=1)
    (ROOT / "docs/index.html").write_text(html, encoding="utf-8", newline="\r\n")
    print(day, {s:len(v) for s,v in catalog.items()}, len(paths), "captures")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("archive", type=Path)
    parser.add_argument("day")
    args = parser.parse_args()
    build(args.archive, args.day)
