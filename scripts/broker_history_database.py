"""Assemble a self-contained DuckDB and verify listed expiries against both brokers."""

import argparse
import hashlib
import json
from pathlib import Path
from datetime import timedelta
from broker_history_store import day_start

import duckdb
import pyarrow.parquet as pq

from broker_history_store import COLUMNS, window_order

SQL_TYPES = {"string": "VARCHAR", "double": "DOUBLE", "int64": "BIGINT", "bool": "BOOLEAN"}
POLICY_VERSION = "4"


def init(db):
    db.execute("SET TimeZone='UTC'")
    db.execute("SET preserve_insertion_order=false")
    db.execute("SET threads=3")
    db.execute("SET memory_limit='3GB'")
    db.execute("""CREATE TABLE IF NOT EXISTS imported_shards(
        kind VARCHAR,shard VARCHAR,input_sha VARCHAR,source_rows BIGINT,stored_rows BIGINT,
        counts VARCHAR,PRIMARY KEY(kind,shard))""")
    for kind, columns in COLUMNS.items():
        schema = ", ".join(name + " " + SQL_TYPES[str(dtype)] for name, dtype in columns)
        db.execute(f"CREATE TABLE IF NOT EXISTS {kind} ({schema}, shard VARCHAR, copies BIGINT)")
    db.execute("""CREATE TABLE IF NOT EXISTS expiry_links(symbol VARCHAR,cycle VARCHAR,ordinal BIGINT,
        session_day DATE,expiry VARCHAR,matched_minutes BIGINT,matched_strikes BIGINT,
        PRIMARY KEY(symbol,cycle,ordinal,session_day))""")
    db.execute(
        "ALTER TABLE expiry_links ADD COLUMN IF NOT EXISTS evidence_method VARCHAR DEFAULT 'calendar_and_traded_candles'"
    )
    db.execute("""CREATE TABLE IF NOT EXISTS observed_contract_sessions AS SELECT DISTINCT symbol,expiry,strike,side,instrument,
        (captured_us // 1000000 + 19800) // 86400 session_id,shard FROM quotes""")
    db.execute("CREATE TABLE IF NOT EXISTS link_build(fingerprint VARCHAR)")
    db.execute(Path(__file__).with_name("broker_history_views.sql").read_text(encoding="utf-8-sig"))


def load(db, root):
    for kind, columns in COLUMNS.items():
        for path in sorted(
            (root / kind).glob("*.parquet"), key=window_order if kind in ("rolling", "dhan_coverage") else None
        ):
            info = pq.read_metadata(path)
            signature = info.metadata[b"input_sha256"].decode()
            previous = db.execute(
                "SELECT input_sha FROM imported_shards WHERE kind=? AND shard=?", [kind, path.name]
            ).fetchone()
            if previous and previous[0] == signature:
                continue
            names = [key for key, _ in columns]
            # Collapse physically identical observations; originals remain in the broker archive.
            selection = ["min(source_file) AS source_file" if name == "source_file" else name for name in names]
            db.begin()
            try:
                db.execute(f"DELETE FROM {kind} WHERE shard=?", [path.name])
                if kind in ("rolling", "candles", "expiries", "session_calendar", "chain_oi"):
                    db.execute("DELETE FROM expiry_links")
                    db.execute("DELETE FROM link_build")
                db.execute(
                    f"""INSERT INTO {kind} SELECT {",".join(selection)},? AS shard,count(*) AS copies
                                FROM read_parquet(?) GROUP BY ALL""",
                    [path.name, str(path)],
                )
                if kind == "quotes":
                    db.execute("DELETE FROM observed_contract_sessions WHERE shard=?", [path.name])
                    db.execute(
                        """INSERT INTO observed_contract_sessions SELECT DISTINCT symbol,expiry,strike,side,instrument,
                        (captured_us // 1000000 + 19800) // 86400,shard FROM quotes WHERE shard=?""",
                        [path.name],
                    )
                rows, copies = db.execute(
                    f"SELECT count(*),coalesce(sum(copies),0) FROM {kind} WHERE shard=?", [path.name]
                ).fetchone()
                if copies != info.num_rows:
                    raise ValueError("source row accounting failed for " + path.name)
                db.execute(
                    "INSERT OR REPLACE INTO imported_shards VALUES (?,?,?,?,?,?)",
                    [kind, path.name, signature, info.num_rows, rows, info.metadata[b"counts"].decode()],
                )
                db.commit()
            except BaseException:
                db.rollback()
                raise
            print("Loaded", path.name, rows, flush=True)


def resolve_expiries(db):
    evidence = db.execute(
        "SELECT kind,shard,input_sha FROM imported_shards WHERE kind IN ('candles','rolling','expiries','session_calendar','chain_oi') ORDER BY ALL"
    ).fetchall()
    signature = hashlib.sha256(json.dumps([POLICY_VERSION, evidence]).encode()).hexdigest()
    if db.execute("SELECT * FROM link_build").fetchone() == (signature,):
        return
    # No calendar is extrapolated before the broker's expiry list begins.
    # Price, volume and OI checks use independently captured, traded Upstox contracts.
    db.begin()
    try:
        db.execute("DELETE FROM expiry_links")
        query = """INSERT INTO expiry_links (symbol,cycle,ordinal,session_day,expiry,matched_minutes,matched_strikes)
        WITH cal AS (
          SELECT symbol,CAST(expiry AS DATE) e,weekly FROM expiries WHERE listed_in_expired_calendar
        ), ranked AS (
          SELECT symbol,cast(session_day AS DATE) session_day,cycle,ordinal,min(expiry) expiry
          FROM session_calendar GROUP BY ALL HAVING count(DISTINCT expiry)=1
        ), traded AS (
          SELECT d.*,CAST(to_timestamp(minute) AT TIME ZONE 'Asia/Kolkata' AS DATE) session_day
          FROM dhan_rolling_minutes d WHERE symbol=$symbol AND minute >= $lo AND minute < $hi AND volume>0 AND oi>0 AND high>low
        ), overlap AS (
          SELECT * FROM traded
        ), matches AS (
          SELECT t.symbol,t.cycle,t.ordinal,t.session_day,u.expiry,t.minute,t.strike,t.side
          FROM overlap t JOIN (SELECT * FROM upstox_reported_candles WHERE symbol=$symbol AND minute >= $lo AND minute < $hi) u USING(symbol,strike,side,minute,open,high,low,close,volume,oi)
          WHERE u.expiry>=CAST(t.session_day AS VARCHAR)
        ), witnessed AS (
          SELECT symbol,cycle,ordinal,session_day,min(expiry) expiry,count(DISTINCT minute) matched_minutes,
                 count(DISTINCT strike) matched_strikes
          FROM matches GROUP BY symbol,cycle,ordinal,session_day
          HAVING count(DISTINCT expiry)=1 AND matched_minutes>=3 AND matched_strikes>=2 AND count(DISTINCT side)=2
        )
        SELECT w.* FROM witnessed w JOIN ranked r USING(symbol,cycle,ordinal,session_day,expiry)
        UNION
        SELECT w.* FROM witnessed w JOIN cal final ON (final.symbol,final.e)=(w.symbol,CAST(w.expiry AS DATE))
        WHERE w.session_day BETWEEN (SELECT min(e) FROM cal WHERE symbol=w.symbol) AND (SELECT max(e) FROM cal WHERE symbol=w.symbol)
          AND NOT EXISTS (SELECT 1 FROM session_calendar sc WHERE sc.symbol=w.symbol AND cast(sc.session_day AS DATE)=w.session_day AND sc.cycle=w.cycle AND sc.ordinal=w.ordinal AND sc.expiry<>w.expiry)
          AND (SELECT count(*) FROM cal c WHERE c.symbol=w.symbol AND c.e BETWEEN w.session_day AND final.e
               AND (w.cycle='WEEK' OR c.weekly=false))=w.ordinal
          AND (w.cycle='WEEK' OR (final.weekly=false AND NOT EXISTS (
               SELECT 1 FROM cal c WHERE c.symbol=w.symbol AND c.e BETWEEN w.session_day AND final.e AND c.weekly IS NULL)))
        """
        ranges = db.execute("""WITH spans AS (SELECT symbol,min(minute) lo,max(minute) hi FROM rolling GROUP BY symbol)
            SELECT e.symbol,greatest(min(CAST(e.expiry AS DATE)),CAST(to_timestamp(s.lo) AT TIME ZONE 'Asia/Kolkata' AS DATE)),
                least(max(CAST(e.expiry AS DATE)),CAST(to_timestamp(s.hi) AT TIME ZONE 'Asia/Kolkata' AS DATE))
            FROM (SELECT symbol,expiry FROM expiries WHERE listed_in_expired_calendar UNION SELECT symbol,session_day FROM session_calendar) e JOIN spans s USING(symbol) GROUP BY e.symbol,s.lo,s.hi""").fetchall()
        for sym, first, last in ranges:
            while first <= last:
                following = min(last + timedelta(days=1), (first.replace(day=1) + timedelta(days=32)).replace(day=1))
                db.execute(
                    query, {"symbol": sym, "lo": day_start(first.isoformat()), "hi": day_start(following.isoformat())}
                )
                first = following
        # For contemporaneous catalogues, corroborate an expiry with a changing contract-specific OI time series.
        oi_query = Path(__file__).with_name("broker_history_oi_links.sql").read_text(encoding="utf-8")
        days = db.execute("""SELECT DISTINCT c.symbol,c.session_day FROM session_calendar c JOIN
            (SELECT symbol,min(minute) lo,max(minute) hi FROM rolling GROUP BY symbol) r USING(symbol)
            WHERE date_diff('day',DATE '1970-01-01',CAST(c.session_day AS DATE)) BETWEEN (r.lo+19800)//86400 AND (r.hi+19800)//86400""").fetchall()
        for symbol, day in days:
            lo = day_start(day)
            db.execute(oi_query, {"symbol": symbol, "day": day, "lo": lo, "hi": lo + 86400})
        db.execute("DELETE FROM link_build")
        db.execute("INSERT INTO link_build VALUES (?)", [signature])
        db.commit()
    except BaseException:
        db.rollback()
        raise


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--shards", type=Path, required=True)
    parser.add_argument("--db", type=Path, required=True)
    args = parser.parse_args()
    args.db.parent.mkdir(parents=True, exist_ok=True)
    with duckdb.connect(str(args.db)) as db:
        init(db)
        load(db, args.shards)
        resolve_expiries(db)
        print(
            "Source accounting",
            db.execute("""SELECT kind,count(*),sum(source_rows),sum(stored_rows)
                  FROM imported_shards GROUP BY kind ORDER BY kind""").fetchall(),
            flush=True,
        )
        print("Corroborated expiry links", db.execute("SELECT count(*) FROM expiry_links").fetchone()[0], flush=True)
        db.execute("CHECKPOINT")


if __name__ == "__main__":
    main()
