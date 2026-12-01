"""Aggregate masked Upstox execution calibration. Never evaluates directional returns."""

import argparse
import csv
from pathlib import Path
import duckdb


def main():
    p = argparse.ArgumentParser()
    p.add_argument("database", type=Path)
    p.add_argument("out", type=Path)
    a = p.parse_args()
    with duckdb.connect(str(a.database), read_only=True) as db:
        result = db.execute("""
            WITH observations AS (
                SELECT *, make_timestamp(captured_us) + interval '330 minutes' AS local_time
                FROM quotes
                WHERE NOT received_only AND capture_status='complete' AND captured_us-book_time_us BETWEEN 0 AND 2000000
                  AND bid>0 AND ask>=bid AND bid_qty>=CASE WHEN symbol='NIFTY' THEN 65 ELSE 30 END
                  AND ask_qty>=CASE WHEN symbol='NIFTY' THEN 65 ELSE 30 END
                  AND abs(strike/NULLIF(spot,0)-1)<=0.02
            ), clocks AS (
                SELECT *, cast(local_time as date) AS day, strftime(local_time,'%H:%M') AS clock
                FROM observations
                WHERE cast(expiry AS date)-cast(local_time AS date) BETWEEN 2 AND 14
                  AND strftime(local_time,'%H:%M') IN ('09:20','09:25','15:15')
                QUALIFY row_number() OVER (PARTITION BY symbol,expiry,strike,side,date_trunc('minute',local_time) ORDER BY captured_us,book_time_us DESC)=1
            )
            SELECT symbol,clock,min(day) first_day,max(day) last_day,count(DISTINCT day) AS sessions,count(*) leg_minutes,
                median((ask-bid)/0.05) median_full_spread_ticks,
                quantile_cont((ask-bid)/0.05,.95) p95_full_spread_ticks,
                avg(cast((ask-bid)>.20+1e-8 AS integer)) fraction_half_spread_over_2_ticks
            FROM clocks GROUP BY symbol,clock ORDER BY symbol,clock
        """)
        with a.out.open("w", newline="") as dest:
            writer = csv.writer(dest)
            writer.writerow([field[0] for field in result.description])
            writer.writerows(result.fetchall())


if __name__ == "__main__":
    main()
