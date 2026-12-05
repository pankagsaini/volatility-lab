#The private combined-history workflow was manually paused as of 5 December 2026. The public five-index Backtest archive runs independently. [Public archive runs](https://github.com/pankagsaini/volatility-lab/actions/workflows/session-archive.yml)

 Private NIFTY and BANKNIFTY minute history

The Dhan backfill covers 27 November 2021 through 26 November 2026 inclusive. Each input is a verified 30-day window for one index. November and December are the only months of 2021 in scope. The capture end, the most recent observation, and the contractual expiry are different dates.

## Processing order

The downloader resumes both indices in order of the earliest outstanding window start. A previously flagged gap gets one early repair opportunity from its saved receipts. A persistent gap goes to the final repair pass so the rest of the archive can advance. One hosted writer owns the broker request budget and the checkpoint lock. The database worker uses the private Drive files. An import consumes zero Dhan or Upstox API requests.

The importer orders completed Dhan ZIPs by window start across both indices. Partially written windows stay in staging until the downloader publishes their ZIP and signed member manifest. A window crossing 1 January contributes to both years. Annual releases filter by actual candle timestamp in Asia/Kolkata. A complete annual export requires the audited inputs for both indices for every overlapping window. The hosted worker publishes the earliest unfinished year as a partial file from verified windows, lists the missing windows inside the database and in its coverage report, and updates the same Drive file as they arrive. The local export enables this behavior with `--allow-partial`. Published window counts describe archive availability. Per-selector coverage, missing IVs, conflicting observations and missing depth remain visible separately.

## Data available

| View or table | Contents |
|---|---|
| `combined_option_minutes` | Full outer merge by underlying, fixed expiry, strike, side and UTC minute. Includes unresolved Dhan rolling series with null expiry, and future Upstox-only sessions. Both vendors retain their own OHLC, IV, volume and OI columns. |
| `historical_strike_iv` | Native Upstox minute-end strike IV. A late or missing receipt leaves a gap. |
| `raw_historical_strike_iv` | Diagnostic view. One minute-end strike IV per identified contract or unresolved rolling series. Uses the latest eligible Upstox observation and falls back to Dhan when native Upstox strike IV is unavailable. The selected source and both leg IVs accompany every value. |
| `strike_iv` | Source, observation time, call IV, put IV, strike IV and selection method. IV values are percentages. |
| `dhan_rolling_minutes` | Valid unambiguous Dhan observations by cycle, ordinal, returned numerical strike, side and minute. The selector offset (e.g. ATM+1) can move between strikes. |
| `dhan_spot` | Index minute candles returned by Dhan's separate index request. Stored source timestamps can include observations outside normal session hours. |
| `upstox_minute_books` | Last eligible top-of-book observation in each minute with positive sized bid and ask, an ordered spread, and a feed time available by the minute end. |
| `upstox_capture_books` | Recorded top-of-book snapshots for which only the capture time is known. |
| `upstox_candles` | Underlying candles and option candles supported by a dated session capture, a contract-specific session batch or a qualified expired instrument on expiry day. |
| `upstox_reported_candles` | Wider broker archive before session-identity checks. Some responses contain observations predating the plausible listing of that contract. |
| `imported_shards`, `dhan_coverage`, `rolling_conflicts`, `candle_conflicts`, `expiry_links` | Input fingerprints and row counts, full-window quality metrics, conflicting keys and the evidence behind resolved expiries. |

A Dhan fixed expiry needs calendar evidence and corroboration. The first method checks exact traded minute OHLC, volume and OI across at least three minutes, two strikes and both sides. For a dated live catalogue, the second method checks changing open interest against listed contract candles or chain observations. Each qualifying leg needs at least six matching minutes, three distinct matching OI values and agreement on a majority of comparable minutes. Both sides and at least two strikes must qualify for exactly one expiry. The evidence method is recorded with the mapping. These session-level mappings are retrospective. Early dates without sufficient evidence remain usable as rolling series. The legacy quote import accepts only records attributed to Upstox. A recorded chain IV has a retrieval time. Depth may also have a feed timestamp. Use minute-end values only after that minute has closed.

A single strike IV uses the broker-reported OTM leg, selected against an observed same-expiry listed futures midpoint when available at that time. Otherwise the method records the observed spot as a proxy. At exact equality it needs both leg IVs from that observation and takes their arithmetic mean. If the selected leg is missing the result is null. Broker calls and puts are always independently accessible. A forward reference affects leg selection only. Black-76 remains available for pricing elsewhere in the lab. The archive never inverts a price to manufacture historical IV.

## Run or query locally

Install the pinned dependencies in `scripts/broker_history/requirements.txt`. Keep all data paths outside the Git checkout.

```sh
python scripts/broker_history/broker_history_store.py --archive BACKTEST.zip --queue queue.sqlite --out SHARDS
python scripts/broker_history/broker_history_legacy.py --archive quote_archive_complete.zip --out SHARDS
python scripts/broker_history/broker_history_store.py --dhan DHAN_HISTORY --out SHARDS
python scripts/broker_history/broker_history_store.py --upstox UPSTOX_CAPTURES --out SHARDS
python scripts/broker_history/broker_history_database.py --shards SHARDS --db combined_history.duckdb
python scripts/broker_history/broker_history_year.py --shards SHARDS --year 2021 --db broker_history_2021.duckdb
```

Open a database with DuckDB. A query for a date or a single instrument is usually fastest.

```sql
SELECT symbol, cycle, ordinal, strike, call_iv_pct, put_iv_pct, strike_iv_pct, strike_iv_method
FROM strike_iv
WHERE provider = 'Dhan' AND symbol = 'NIFTY' AND cycle = 'WEEK' AND ordinal = 1
  AND observed_us = epoch_us(TIMESTAMPTZ '2021-12-28 13:09:00+05:30')
ORDER BY strike;
```

The hosted sync reads the private Drive source folders and updates the closed, checksum-verified baseline. It also publishes calendar years in chronological order to the same private folder, at most one per run. A year becomes complete when every overlapping Dhan ZIP for both indices matches the processed Drive revision. Updated inputs invalidate the affected release. For initial publication, run `scripts/broker_history/broker_history_cloud.py --stamp-db combined_history.duckdb --dhan DHAN_HISTORY --upstox UPSTOX_CAPTURES`, close the file and place it in the private folder named `Volatility Lab - combined broker history` beside the live archive. While the consolidated database is being built, the hosted worker can independently publish the earliest ready annual database directly from the original private Drive archives. The accompanying annual status file lists the exact missing windows for the next year. Scheduled updates leave the broker capture Apps Script and its quota untouched. Raw broker receipts and resume checkpoints are the audit trail. Canonical views collapse identical observations and quarantine disagreements.

[Upstox option chain](https://upstox.com/developer/api-documentation/get-pc-option-chain/) · [Upstox expired candles](https://upstox.com/developer/api-documentation/get-expired-historical-candle-data/) · [Dhan rolling options](https://dhan.co/support/platforms/dhanhq-api/do-dhan-provides-expired-options-data-via-the-api-s/)
