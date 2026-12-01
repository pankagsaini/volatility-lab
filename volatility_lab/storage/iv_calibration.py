"""Measure same-contract broker IV differences on private archive data, offline."""

import argparse
from contextlib import contextmanager
from datetime import date, datetime, time, timedelta, timezone
from functools import lru_cache
from hashlib import sha256
from hashlib import file_digest
import json
from math import isfinite
from pathlib import Path

IST = timezone(timedelta(hours=5, minutes=30))
SYMBOLS = ("NIFTY", "BANKNIFTY")
STRIKE_STEP = {"NIFTY": 50, "BANKNIFTY": 100}


def bounds(start=None, end=None):
    """Inclusive IST session dates, returned as [lo, hi) UTC epoch seconds."""
    left = date.fromisoformat(str(start)) if start else date(1970, 1, 1)
    right = date.fromisoformat(str(end)) if end else date(2100, 1, 1)
    if left > right:
        raise ValueError("start follows end")
    return tuple(int(datetime.combine(day, time.min, IST).timestamp()) for day in (left, right + timedelta(days=1)))


def fingerprint(report):
    return sha256(json.dumps(report, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()).hexdigest()


def file_sha256(path):
    """Attest the exact bytes of a closed DuckDB release, including derived expiry evidence."""
    path = Path(path).resolve()
    wal = Path(str(path) + ".wal")
    before = path.stat()
    if wal.exists():
        raise ValueError("A checkpointed, closed DuckDB release is required")
    identity = (before.st_dev, before.st_ino, before.st_size, before.st_mtime_ns, before.st_ctime_ns)
    digest = _verified_bytes(path, identity)
    after = path.stat()
    if wal.exists() or identity != (after.st_dev, after.st_ino, after.st_size, after.st_mtime_ns, after.st_ctime_ns):
        raise ValueError("DuckDB release changed during verification")
    return digest


@lru_cache(maxsize=24)
def _verified_bytes(path, identity):
    # Frozen releases are immutable. A replacement or ordinary write forces a
    # fresh digest. Avoid re-reading multi-GB releases for each fixed-leg lookup.
    with path.open("rb") as stream:
        return file_digest(stream, "sha256").hexdigest()


@contextmanager
def read_release(path, *, attest):
    import duckdb

    digest = file_sha256(path) if attest else None
    with duckdb.connect(str(path), read_only=True) as db:
        yield db, digest
        if attest and file_sha256(path) != digest:
            raise ValueError("DuckDB release changed during read")


def overlap_report(db, start=None, end=None, *, scale=1.0, offset_pp=0.0):
    """Keep raw differences and score the specified candidate independently. No auto-approval."""
    if not isfinite(scale) or scale <= 0 or not isfinite(offset_pp):
        raise ValueError("invalid calibration transform")
    lo, hi = bounds(start, end)
    out = {"schema": 2, "start": start, "end": end, "scale": scale, "offset_pp": offset_pp, "symbols": {}}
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
                           max(trading_day)::VARCHAR last_session,median(raw_pp) median_diff_pp,avg(raw_pp ORDER BY expiry,strike,side,minute) mean_diff_pp,
                           quantile_cont(raw_pp,0.95) p95_diff_pp,quantile_cont(abs(raw_pp),0.95) p95_abs_diff_pp,
                           median(dhan/upstox) median_raw_ratio,quantile_cont(abs(residual),0.95) p95_abs_residual_pp
                           FROM comparison""")
        summary = dict(zip([c[0] for c in result.description], result.fetchone()))
        summary.update(eligible_dhan=n_d, eligible_upstox=n_u)
        # Keep WEEK/MONTH occurrences as separate scope evidence here, but not in the distribution above.
        cells = db.execute(
            """WITH aliases AS (
              SELECT symbol,cycle,ordinal,strike,side,minute,min(selector) selector,count(DISTINCT selector) n
              FROM rolling WHERE symbol=$symbol AND minute>=$lo AND minute<$hi GROUP BY ALL
            ), grounds AS (
              SELECT r.*,c.trading_day,c.residual,a.n,a.selector,
                     try_cast(r.strike/$step-round(r.spot/$step) AS BIGINT) k
              FROM comparison c JOIN dhan_contract_minutes r USING(symbol,expiry,strike,side,minute)
              JOIN aliases a ON (r.symbol,r.cycle,r.ordinal,r.strike,r.side,r.minute)
                              =(a.symbol,a.cycle,a.ordinal,a.strike,a.side,a.minute)
              WHERE c.dhan=r.iv_pct AND r.expiry_source IN ('calendar_and_traded_candles','dated_catalogue_and_changing_open_interest')
            ), verified AS (
              SELECT *, CASE WHEN n=1 AND spot>0 AND isfinite(spot) AND strike>0 AND strike%$step=0
                    AND abs(spot%$step-$step/2.0)>1e-8 AND side IN ('CE','PE')
                    AND selector=format('{}_{}_ATM{}_{}',cycle,ordinal,
                        CASE WHEN k=0 THEN '' WHEN k>0 THEN '+'||k ELSE k::VARCHAR END,
                        CASE WHEN side='CE' THEN 'CALL' ELSE 'PUT' END)
                    THEN selector END eligible_selector
              FROM grounds
            )
            SELECT eligible_selector,count(*) pairs,count(distinct trading_day) sessions,
                   quantile_cont(abs(residual),0.95) p95
            FROM verified GROUP BY eligible_selector ORDER BY eligible_selector""",
            {**params, "step": STRIKE_STEP[symbol]},
        ).fetchall()
        summary["excluded_selector_pairs"] = sum(n for name, n, _, _ in cells if name is None)
        summary["selectors"] = {
            name: {"matches": n, "sessions": days, "p95_abs_residual_pp": err}
            for name, n, days, err in cells
            if name is not None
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
    parser.add_argument(
        "--release-db",
        action="append",
        type=Path,
        default=[],
        help="Exact frozen read database or annual release directory to attest. Repeatable; omit for diagnostics only.",
    )
    args = parser.parse_args()
    from volatility_lab.storage.unified_history import _database_files

    releases = set()
    for path in args.release_db:
        files = _database_files(path)
        if not files:
            parser.error(f"No annual DuckDB releases in {path}")
        releases.update(file_sha256(f) for f in files)
    with read_release(args.db, attest=True) as (con, evidence):
        report = overlap_report(con, args.start, args.end, scale=args.scale, offset_pp=args.offset_pp)
    report.update(calibration_db_sha256=evidence, release_db_sha256=sorted(releases))
    print(json.dumps({"report": report, "report_sha256": fingerprint(report)}, indent=2, allow_nan=False))


if __name__ == "__main__":
    main()
