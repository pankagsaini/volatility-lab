INSERT INTO expiry_links
WITH ranked AS (
    SELECT cycle,ordinal,min(expiry) expiry FROM session_calendar
    WHERE symbol=$symbol AND session_day=$day GROUP BY ALL HAVING count(DISTINCT expiry)=1
), rolling_day AS (
    SELECT cycle,ordinal,strike,side,minute,oi FROM dhan_rolling_minutes
    WHERE symbol=$symbol AND minute >= $lo AND minute < $hi AND oi>0
), raw_marks AS (
    SELECT expiry,strike,side,minute,oi FROM upstox_candles
    WHERE symbol=$symbol AND minute >= $lo AND minute < $hi AND oi>0 AND side IN ('PE','CE')
    UNION ALL
    SELECT expiry,strike,side,minute,oi FROM chain_oi
    WHERE symbol=$symbol AND minute >= $lo AND minute < $hi
    QUALIFY dense_rank() OVER (PARTITION BY expiry,strike,side,minute ORDER BY observed_us DESC)=1
), marks AS (
    SELECT expiry,strike,side,minute,min(oi) oi FROM raw_marks GROUP BY ALL HAVING count(DISTINCT oi)=1
), comparison AS (
    SELECT d.cycle,d.ordinal,m.expiry,d.strike,d.side,d.minute,d.oi,(d.oi=m.oi) agrees
    FROM rolling_day d JOIN marks m USING(strike,side,minute)
), contract_witness AS (
    SELECT cycle,ordinal,expiry,strike,side FROM comparison GROUP BY ALL
    HAVING count(*) FILTER (WHERE agrees)>=6 AND count(DISTINCT oi) FILTER (WHERE agrees)>=3
       AND count(*) FILTER (WHERE agrees)*2>count(*)
), candidates AS (
    SELECT c.cycle,c.ordinal,c.expiry,count(DISTINCT c.minute) matched_minutes,count(DISTINCT c.strike) matched_strikes
    FROM comparison c JOIN contract_witness w USING(cycle,ordinal,expiry,strike,side) WHERE agrees
    GROUP BY c.cycle,c.ordinal,c.expiry HAVING matched_strikes>=2 AND count(DISTINCT c.side)=2
), unique_candidate AS (
    SELECT * FROM candidates QUALIFY count(*) OVER (PARTITION BY cycle,ordinal)=1
)
SELECT $symbol,u.cycle,u.ordinal,CAST($day AS DATE),u.expiry,u.matched_minutes,u.matched_strikes,'dated_catalogue_and_changing_open_interest'
FROM unique_candidate u JOIN ranked r USING(cycle,ordinal,expiry)
WHERE NOT EXISTS (SELECT 1 FROM expiry_links e WHERE e.symbol=$symbol AND e.session_day=CAST($day AS DATE)
                  AND e.cycle=u.cycle AND e.ordinal=u.ordinal);
