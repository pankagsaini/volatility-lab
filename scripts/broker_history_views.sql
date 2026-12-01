-- UTC epoch seconds identify market minutes. Quote times retain microseconds.
CREATE OR REPLACE VIEW upstox_reported_candles AS
SELECT symbol, expiry, strike, side, minute, min(instrument) instrument,
       min(open) open, min(high) high, min(low) low, min(close) close,
       min(volume) volume, min(oi) oi, sum(copies) source_rows,
       bool_or(source_file LIKE 'candles_%' OR source_file LIKE 'Upstox_Friday_%') session_batch
FROM candles GROUP BY symbol, expiry, strike, side, minute
HAVING count(DISTINCT (split_part(instrument,'|',1),split_part(instrument,'|',2),open,high,low,close,volume,oi))=1;

-- Token history can predate the actual listing. Require independent session identity for research.
CREATE OR REPLACE VIEW upstox_candles AS
SELECT c.*, CASE WHEN c.side='SPOT' THEN 'underlying'
                 WHEN session_batch THEN 'session_contract_batch'
                 WHEN w.instrument IS NOT NULL THEN 'captured_contract_session'
                 ELSE 'qualified_expiry_day' END identity_basis
FROM upstox_reported_candles c LEFT JOIN
    (SELECT DISTINCT symbol,expiry,strike,side,instrument,session_id FROM observed_contract_sessions) w
ON (c.symbol,c.expiry,c.strike,c.side,split_part(c.instrument,'|',1)||'|'||split_part(c.instrument,'|',2),
    (c.minute+19800)//86400)=(w.symbol,w.expiry,w.strike,w.side,w.instrument,w.session_id)
WHERE c.side='SPOT' OR session_batch OR w.instrument IS NOT NULL OR
    (split_part(c.instrument,'|',3)=strftime(try_cast(c.expiry AS DATE),'%d-%m-%Y')
     AND (c.minute+19800)//86400=date_diff('day', DATE '1970-01-01',try_cast(c.expiry AS DATE)));

CREATE OR REPLACE VIEW candle_conflicts AS
SELECT symbol, expiry, strike, side, minute, count(DISTINCT (split_part(instrument,'|',1),split_part(instrument,'|',2),open,high,low,close,volume,oi)) variants
FROM candles GROUP BY symbol, expiry, strike, side, minute HAVING variants > 1;

CREATE OR REPLACE VIEW dhan_rolling_minutes AS
SELECT symbol, cycle, ordinal, strike, side, minute, min(open) open, min(high) high, min(low) low,
       min(close) close, min(volume) volume, min(oi) oi, min(spot) spot,
       CASE WHEN min(iv)>0 THEN min(iv) END iv_pct, min(selector) example_selector, sum(copies) source_rows
FROM rolling
WHERE strike>0 AND low>=0 AND low<=least(open,close) AND high>=greatest(open,close)
      AND (volume IS NULL OR volume>=0) AND (oi IS NULL OR oi>=0)
GROUP BY symbol, cycle, ordinal, strike, side, minute
HAVING count(DISTINCT (open,high,low,close,volume,oi,spot,iv))=1;

CREATE OR REPLACE VIEW rolling_conflicts AS
SELECT symbol, cycle, ordinal, strike, side, minute, count(DISTINCT (open,high,low,close,volume,oi,spot,iv)) variants
FROM rolling GROUP BY symbol, cycle, ordinal, strike, side, minute HAVING variants>1;

CREATE OR REPLACE VIEW upstox_chain_observations AS
SELECT *, iv_time_us // 60000000 * 60 iv_minute, book_time_us // 60000000 * 60 book_minute,
       bid>0 AND ask>=bid AND bid_qty>0 AND ask_qty>0 AS valid_book,
       NOT received_only AND captured_us>=book_time_us AND captured_us-book_time_us<=120000000 AS fresh_exchange_time
FROM quotes;

-- Only an unambiguous, same-minute observation available by the end of that bar is joinable.
-- The receive-time-only book remains accessible in upstox_chain_observations with its explicit label.
CREATE OR REPLACE VIEW upstox_minute_books AS
WITH timed AS (
    SELECT * FROM upstox_chain_observations
    WHERE fresh_exchange_time AND valid_book AND captured_us < (book_minute+60)*1000000
    QUALIFY dense_rank() OVER (PARTITION BY symbol,expiry,strike,side,book_minute ORDER BY book_time_us DESC)=1
)
SELECT symbol,expiry,strike,side,book_minute AS minute,min(bid) bid,min(ask) ask,
       min(bid_qty) bid_qty,min(ask_qty) ask_qty,min(book_time_us) book_time_us,min(captured_us) available_us
FROM timed GROUP BY symbol,expiry,strike,side,book_minute
HAVING count(DISTINCT (instrument,bid,ask,bid_qty,ask_qty))=1;

CREATE OR REPLACE VIEW upstox_minute_ivs AS
WITH latest AS (
    SELECT * FROM upstox_chain_observations
    WHERE iv_time_us IS NOT NULL AND captured_us < (iv_minute+60)*1000000
    QUALIFY dense_rank() OVER (PARTITION BY symbol,expiry,strike,side,iv_minute ORDER BY iv_time_us DESC)=1
)
SELECT symbol,expiry,strike,side,iv_minute AS minute,min(iv_time_us) AS iv_time_us,
       CASE WHEN min(iv_pct)>0 THEN min(iv_pct) END AS iv_pct,min(spot) spot
FROM latest GROUP BY symbol,expiry,strike,side,iv_minute
HAVING count(DISTINCT (instrument,iv_pct,spot))=1;

CREATE OR REPLACE VIEW dhan_contract_minutes AS
SELECT d.*, m.expiry, m.evidence_method expiry_source
FROM dhan_rolling_minutes d LEFT JOIN expiry_links m
ON (d.symbol,d.cycle,d.ordinal,CAST(to_timestamp(d.minute) AT TIME ZONE 'Asia/Kolkata' AS DATE))
  =(m.symbol,m.cycle,m.ordinal,m.session_day);

-- A weekly and monthly selector can describe the very same listed contract.
CREATE OR REPLACE VIEW dhan_unique_contract_minutes AS
SELECT symbol,expiry,strike,side,minute,CASE WHEN expiry IS NULL THEN cycle END cycle,
       CASE WHEN expiry IS NULL THEN ordinal END ordinal,min(expiry_source) expiry_source,
       min(open) open,min(high) high,min(low) low,min(close) close,min(volume) volume,min(oi) oi,
       min(spot) spot,min(iv_pct) iv_pct
FROM dhan_contract_minutes GROUP BY ALL
HAVING count(DISTINCT (open,high,low,close,volume,oi,spot,iv_pct))=1;

CREATE OR REPLACE VIEW upstox_capture_books AS
WITH latest AS (
    SELECT * FROM upstox_chain_observations
    WHERE received_only AND valid_book AND captured_us<(book_minute+60)*1000000
    QUALIFY dense_rank() OVER (PARTITION BY symbol,expiry,strike,side,book_minute ORDER BY book_time_us DESC)=1
)
SELECT symbol,expiry,strike,side,book_minute AS minute,min(bid) observed_bid,min(ask) observed_ask,
       min(book_time_us) observed_us
FROM latest GROUP BY symbol,expiry,strike,side,book_minute
HAVING count(DISTINCT (instrument,bid,ask,bid_qty,ask_qty))=1;

CREATE OR REPLACE VIEW combined_option_minutes AS
WITH upstox AS (
    SELECT symbol,expiry,strike,side,minute,u.open upstox_open,u.high upstox_high,
           u.low upstox_low,u.close upstox_close,u.volume upstox_volume,u.oi upstox_oi,u.identity_basis upstox_candle_identity,
           b.bid upstox_bid,b.ask upstox_ask,b.book_time_us,b.available_us,
           c.observed_bid upstox_capture_bid,c.observed_ask upstox_capture_ask,c.observed_us,
           i.iv_pct upstox_leg_iv_pct,i.iv_time_us,i.spot upstox_spot
    FROM (SELECT * FROM upstox_candles WHERE side IN ('CE','PE')) u
    FULL JOIN upstox_minute_books b USING(symbol,expiry,strike,side,minute)
    FULL JOIN upstox_capture_books c USING(symbol,expiry,strike,side,minute)
    FULL JOIN upstox_minute_ivs i USING(symbol,expiry,strike,side,minute)
)
SELECT symbol,expiry,strike,side,minute,d.cycle,d.ordinal,d.expiry_source,
       d.open dhan_open,d.high dhan_high,d.low dhan_low,d.close dhan_close,d.volume dhan_volume,d.oi dhan_oi,
       d.spot dhan_spot,d.iv_pct dhan_leg_iv_pct,u.* EXCLUDE(symbol,expiry,strike,side,minute),
       CASE WHEN u.upstox_close IS NOT NULL AND d.close IS NOT NULL
            THEN (d.open,d.high,d.low,d.close,d.volume,d.oi) IS NOT DISTINCT FROM
                 (u.upstox_open,u.upstox_high,u.upstox_low,u.upstox_close,u.upstox_volume,u.upstox_oi)
            END candle_fields_agree,
       d.iv_pct - u.upstox_leg_iv_pct iv_difference_pp,
       CASE WHEN d.symbol IS NOT NULL AND u.symbol IS NOT NULL THEN 'both' WHEN d.symbol IS NOT NULL THEN 'Dhan' ELSE 'Upstox' END providers
FROM dhan_unique_contract_minutes d FULL JOIN upstox u USING(symbol,expiry,strike,side,minute);

-- Keep each provider's original observation time and option series together.
CREATE OR REPLACE VIEW strike_iv AS
WITH legs AS (
    SELECT 'Dhan' AS provider,d.symbol,d.expiry,d.cycle,d.ordinal,d.strike,d.side,
           d.minute*1000000 observed_us,(d.minute+60)*1000000 available_us,d.spot,d.iv_pct FROM dhan_unique_contract_minutes d
    UNION ALL
    SELECT 'Upstox',symbol,expiry,NULL,NULL,strike,side,iv_time_us,captured_us,spot,
           CASE WHEN iv_pct>0 THEN iv_pct END FROM upstox_chain_observations WHERE iv_time_us IS NOT NULL
), paired AS (
    SELECT provider,symbol,expiry,cycle,ordinal,strike,observed_us,max(available_us) available_us,
       CASE WHEN count(DISTINCT iv_pct) FILTER (WHERE side='CE')=1
            THEN max(iv_pct) FILTER (WHERE side='CE') END call_iv_pct,
       CASE WHEN count(DISTINCT iv_pct) FILTER (WHERE side='PE')=1
            THEN max(iv_pct) FILTER (WHERE side='PE') END put_iv_pct,
       min(spot) FILTER (WHERE spot>0) spot_low,max(spot) FILTER (WHERE spot>0) spot_high
    FROM legs GROUP BY provider,symbol,expiry,cycle,ordinal,strike,observed_us
), marks AS (
    SELECT symbol,expiry,received_us,received_us // 60000000 ref_minute,(min(bid)+min(ask))/2 forward_mid
    FROM forwards GROUP BY symbol,expiry,received_us HAVING count(DISTINCT (instrument,feed_us,bid,ask))=1
), reference AS (
    SELECT p.*,f.forward_mid,f.received_us AS forward_available_us,
           coalesce(f.forward_mid,spot_low) ref_low,coalesce(f.forward_mid,spot_high) ref_high,
           CASE WHEN f.forward_mid IS NOT NULL THEN 'listed_future' ELSE 'spot' END basis
    FROM paired p ASOF LEFT JOIN marks f
    ON p.symbol=f.symbol AND p.expiry=f.expiry AND p.observed_us // 60000000=f.ref_minute
    AND (CASE WHEN p.provider='Dhan' THEN p.observed_us+59999999 ELSE p.observed_us END)>=f.received_us
)
SELECT *,CASE WHEN strike>ref_high THEN call_iv_pct WHEN strike<ref_low THEN put_iv_pct
              WHEN strike=ref_low AND strike=ref_high THEN (call_iv_pct+put_iv_pct)/2 END strike_iv_pct,
       CASE WHEN strike>ref_high AND call_iv_pct IS NOT NULL THEN basis||'_otm_call'
            WHEN strike<ref_low AND put_iv_pct IS NOT NULL THEN basis||'_otm_put'
            WHEN strike=ref_low AND strike=ref_high AND call_iv_pct IS NOT NULL AND put_iv_pct IS NOT NULL
            THEN basis||'_atm_two_leg_mean' END strike_iv_method
FROM reference;

-- One broker-observed strike IV per fixed contract and minute, or per identifiable rolling series.
-- A historical Dhan minute is eligible only at bar close. Native Upstox IV must have arrived by then.
CREATE OR REPLACE VIEW raw_historical_strike_iv AS
WITH latest_by_provider AS (
    SELECT *,observed_us // 60000000 * 60 AS minute
    FROM strike_iv
    WHERE available_us <= ((observed_us // 60000000)+1)*60000000
    QUALIFY row_number() OVER (
      PARTITION BY provider,symbol,expiry,cycle,ordinal,strike,minute ORDER BY observed_us DESC
    )=1
)
SELECT * FROM latest_by_provider
QUALIFY row_number() OVER (
    PARTITION BY symbol,expiry,cycle,ordinal,strike,minute
    ORDER BY (strike_iv_pct IS NULL), (provider<>'Upstox')
)=1;


-- Native minute-end history. Cross-broker calibration is scoped in the unified reader.
CREATE OR REPLACE VIEW historical_strike_iv AS
SELECT *, observed_us // 60000000 * 60 AS minute
FROM strike_iv
WHERE provider='Upstox' AND available_us <= ((observed_us // 60000000)+1)*60000000
QUALIFY row_number() OVER (
    PARTITION BY symbol,expiry,cycle,ordinal,strike,minute ORDER BY observed_us DESC
)=1;
