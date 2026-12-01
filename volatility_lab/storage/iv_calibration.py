"""Measure same-contract broker IV differences on private archive data, offline."""

import argparse
from datetime import date, datetime, time, timedelta, timezone
from hashlib import sha256
import json
from math import isfinite
from pathlib import Path

IST = timezone(timedelta(hours=5, minutes=30))
SYMBOLS = ("NIFTY", "BANKNIFTY")


def bounds(start=None, end=None):
    """Inclusive IST session dates, returned as [lo, hi) UTC epoch seconds."""
    left = date.fromisoformat(str(start)) if start else date(1970, 1, 1)
    right = date.fromisoformat(str(end)) if end else date(2100, 1, 1)
    if left > right:
        raise ValueError("start follows end")
    return tuple(int(datetime.combine(day, time.min, IST).timestamp()) for day in (left, right + timedelta(days=1)))


def fingerprint(report):
    return sha256(json.dumps(report, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()).hexdigest()


def overlap_report(db, start=None, end=None, *, scale=1.0, offset_pp=0.0):
    """Keep raw differences and score the specified candidate independently. No auto-approval."""
    if not isfinite(scale) or scale <= 0 or not isfinite(offset_pp):
        raise ValueError("invalid calibration transform")
    lo, hi = bounds(start, end)
    out = {"schema": 1, "start": start, "end": end, "scale": scale, "offset_pp": offset_pp, "symbols": {}}
    for symbol in SYMBOLS:
        params = {"symbol": symbol, "lo": lo, "hi": hi}
        d = """SELECT symbol,expiry,strike,side,minute,iv_pct
               FROM dhan_unique_contract_minutes WHERE symbol=$symbol AND minute >= $lo AND minute < $hi
               AND expiry IS NOT NULL AND expiry_source IN ('calendar_and_traded_candles','dated_catalogue_and_changing_open_interest')
               AND isfinite(iv_pct) AND iv_pct>0"""
        u = """SELECT symbol,expiry,strike,side,minute,iv_pct FROM upstox_minute_ivs
               WHERE symbol=$symbol AND minute >= $lo AND minute < $hi AND isfinite(iv_pct) AND iv_pct>0"""
        n_d = db.execute("SELECT count(*) FROM (" + d + ")", params).fetchone()[0]
        n_u = db.execute("SELECT count(*) FROM (" + u + ")", params).fetchone()[0]
        # Materialize only the comparatively small set of verified matches for both statistics below.
        db.execute(
            f"""CREATE OR REPLACE TEMP TABLE comparison AS
                   SELECT symbol,expiry,strike,side,minute, DATE '1970-01-01' + ((minute+19800)//86400)::INTEGER AS trading_day,
                     d.iv_pct dhan, u.iv_pct upstox, d.iv_pct-u.iv_pct raw_pp,
                     d.iv_pct*$scale+$offset-u.iv_pct residual
                   FROM ({d}) d JOIN ({u}) u USING(symbol,expiry,strike,side,minute)""",
            {**params, "scale": scale, "offset": offset_pp},
        )
        result = db.execute("""SELECT count(*) matches,count(distinct trading_day) sessions,count(distinct expiry) expiries,
                           count(distinct strike) strikes,count(distinct side) sides,min(trading_day)::VARCHAR first_session,
                           max(trading_day)::VARCHAR last_session,median(raw_pp) median_diff_pp,avg(raw_pp) mean_diff_pp,
                           quantile_cont(raw_pp,0.95) p95_diff_pp,quantile_cont(abs(raw_pp),0.95) p95_abs_diff_pp,
                           median(dhan/upstox) median_raw_ratio,quantile_cont(abs(residual),0.95) p95_abs_residual_pp
                           FROM comparison""")
        summary = dict(zip([c[0] for c in result.description], result.fetchone()))
        summary.update(eligible_dhan=n_d, eligible_upstox=n_u)
        # Keep WEEK/MONTH occurrences as separate scope evidence here, but not in the distribution above.
        cells = db.execute("""SELECT example_selector,count(*) pairs,count(distinct trading_day) sessions,
                          quantile_cont(abs(residual),0.95) p95
                          FROM comparison c JOIN dhan_contract_minutes r USING(symbol,expiry,strike,side,minute)
                          WHERE c.dhan=r.iv_pct AND r.expiry_source IN ('calendar_and_traded_candles','dated_catalogue_and_changing_open_interest')
                          GROUP BY example_selector ORDER BY example_selector""").fetchall()
        summary["selectors"] = {
            name: {"matches": n, "sessions": days, "p95_abs_residual_pp": err} for name, n, days, err in cells
        }
        out["symbols"][symbol] = summary
    return out


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", required=True, type=Path)
    parser.add_argument("--start", help="first IST session, inclusive")
    parser.add_argument("--end", help="last IST session, inclusive")
    parser.add_argument("--scale", type=float, default=1.0)
    parser.add_argument("--offset-pp", type=float, default=0.0)
    args = parser.parse_args()
    import duckdb

    with duckdb.connect(str(args.db), read_only=True) as con:
        report = overlap_report(con, args.start, args.end, scale=args.scale, offset_pp=args.offset_pp)
    print(json.dumps({"report": report, "report_sha256": fingerprint(report)}, indent=2, allow_nan=False))


if __name__ == "__main__":
    main()
