# Offline broker IV history

`volatility_lab.storage.unified_history` reads private DuckDB releases and accepted Upstox snapshot documents. Its only inputs are local files and the capture supplied by the caller. Raw vendor values remain in the broker archive.

## Daily observations

Use `daily_surface(symbol, cycle=None, start=None, end=None, db_path=None, calibration_path=None)` with keyword arguments after the symbol. Date bounds are inclusive IST dates. NIFTY defaults to WEEK and also supports MONTH. BANKNIFTY uses MONTH. The first three listed expiries in the chosen cycle represent front, next and far. The monthlies require the dated option and futures listings. Each row belongs to one symbol, cycle, date and provider.

The sample minute starts at 15:15 IST. This fixed clock makes archived and future samples comparable. Missing minutes and sessions outside that clock remain gaps. Earlier calendar years 2021–2022 require an actual observation on a weekday at that clock. For a live capture, use `capture_surface(capture, symbol, cycle=...)`. It requires the chain timestamp and receipt in the sample minute and selects the last observed chain per expiry. The database reader requires an unambiguous day-specific ordinal mapping for native chains.

ATM is the nearest 50-point NIFTY or 100-point BANKNIFTY strike to the reported spot. Exact halfway ties and conflicting centers are ineligible. A Dhan leg must match both its returned strike and signed selector. Each ATM IV is the arithmetic mean of positive CE and PE IV at that strike. For k = 2, 3, 5, the front wing fields use the returned IV at ATM−k PE and ATM+k CE. Skew is put IV minus call IV. Butterfly is mean wing IV minus front ATM IV. Term slope is next ATM IV minus front ATM IV. Annualized IVs are in percent and differences are percentage points. `vrp_points` subtracts a caller-supplied, tenor-aligned annualized RV in percent, subject to its availability timestamp.

The database defaults to `VOLAB_BROKER_HISTORY_DB`, a file or directory of annual `broker_history_YYYY.duckdb` releases. An absent database returns an empty series and requires no DuckDB installation. If multiple versions of a year exist, choose the intended file explicitly. A native front ATM has priority for the whole daily observation. Absent wings or later expiries stay null, preserving the broker and clock of each spread. A Dhan rolling row carries the verified front expiry and its `expiry_source` when the session has a unique, independent calendar/candle or dated-catalogue/changing-open-interest link. Unresolved rows leave both fields null. For an identified trade, use `fixed_leg_iv(symbol, expiry, strike, side, minute, as_of=...)`. It preserves the listed identity, requires a closed minute, and accepts historical Dhan only for an independently corroborated expiry. The return value contains side IV and provenance. Execution prices require the separate quote-evidence path.

The archived collector reports from 20 October through 13 November 2026 can carry the collection start in `retrieved_at`. For these reports the historical dashboard publisher checks the start against the filename and every receipt against the recorded fetch duration. It uses the actual chain minute and makes the recovered surface available from the following IST midnight or a later explicit availability timestamp. The original report and receipt timestamps stay in the private archive.

## Calibration review

Install the pinned private worker requirements for offline analysis. Run this against a database that includes both verified Dhan contract minutes and native Upstox chain IVs.

```sh
python -m volatility_lab.storage.iv_calibration --db /private/overlap.duckdb --start 2026-11-16 --end 2026-11-23
```

The output includes both eligible row counts and exact matches by symbol, expiry, numerical strike, side and minute. Raw differences use Dhan minus Upstox in the units reported by the respective brokers. The median ratio is Dhan / Upstox. A candidate transform `scale * raw_Dhan + offset_pp` is scored separately. Use `--scale` and `--offset-pp` to evaluate a documented convention. Ratios or low residuals alone cannot identify day count or annualization.

Schema 2 records the SHA-256 of the closed overlap database. A diagnostic run has an empty release list. To prepare a calibration for a frozen archive, add `--release-db /private/annual` to the command. This hashes every annual database in the selected directory. Repeat the option for separately selected files. The historical read databases may cover different dates from the overlap database. The reader accepts Dhan only from files whose exact SHA-256 is in this report. A replacement release requires a new review. Store the complete report and its SHA-256 in a private JSON file. To release Dhan values, a reviewer must add `approvals` keyed by symbol and configure `VOLAB_IV_CALIBRATION` or pass the path explicitly. Each approval requires a reviewer, `reviewed_at`, `archive_available_at` for the specific release, documented `unit_evidence` and `annualization_evidence`, a justified `max_p95_residual_pp`, and the ISO dates `valid_from` and `valid_through`. Timestamps require an explicit offset. The validity interval is bounded by the one-time seed, 2021-11-27 through 2026-11-26. An unsigned report produces native Upstox observations only. A modified report or an invalid approval raises an error.

Acceptance requires at least two matched sessions, two strikes and both sides, and an overall absolute 95th-percentile residual within the reviewer's limit. The selector evidence excludes ambiguous selector aliases, halfway ties, and disagreement between the reported strike, side, spot and signed selector. The report counts these exclusions separately. The fixed-contract population retains the verified matches used to measure raw provider differences. Only selector groups that independently pass that residual limit over two or more sessions are eligible. These minimum counts are software checks. Reviewers remain responsible for economic representativeness across the declared validity interval, including expiry regimes, volatility levels and changes in vendor methodology. The returned calibration ID binds the report and the approval.

`available_at` gates as-known replay. Direct Upstox captures require the completed report timestamp to cover all contributing receipts. A later explicit report availability timestamp controls replay when present. A native daily row reconstructed with the database's day-only ordinal map becomes eligible at the following IST midnight. Dhan becomes available only after bar close, calibration review, and availability of the source archive release. Dated Dhan daily and fixed-contract reads also require the following IST midnight for the session-wide expiry evidence. Historic rows can therefore supply a retrospective distribution today while remaining ineligible for a decision originally made before release or review.


## Using the approved daily seed

Set `VOLAB_IV_SURFACE_SEED` to the local copy of the private aggregate and `UNIFIED_IV_SEED_SHA256` to its published SHA-256. Daily analytics and backtest signal loaders then verify the same bytes as the Pages publisher. A dated native database observation takes precedence on its session. The aggregate supplies only its approved default-cycle daily metrics. Fixed-contract reads still require their separately calibrated database inputs. Each seed row retains the review availability timestamp when used for a historical decision.

The dashboard computes close IV minus GARCH and EGARCH at the exchange close. Each comparison requires a dated front contract, the index feed and option-chain receipt in the close minute, and a positive call and put IV at the same unambiguous ATM strike. Forecasts use completed index candles through that date and the observed expiry. The published close history contains the training-input SHA-256, actual fit time, model version and signed difference in the current norms. A missing estimate stays unavailable. Percentiles require 20 prior eligible dates within three calendar days of the target DTE.

## Dashboard volatility history

The IV/HV and spread charts use closing observations for the nearest expiry strictly after each session. Their sources include archived broker IV and labeled estimates from exchange closing prices. The default range is ten sessions.

The chart connects observations across a missing trading session with a dotted line. The missing session has no IV point and contributes nothing to the distribution. The historical calendar includes the full Saturday sessions on 20 January 2024 and 1 February 2025. [NSE January session circular](https://nsearchives.nseindia.com/content/circulars/MSD60340.pdf) · [NSE Budget session circular](https://nsearchives.nseindia.com/content/circulars/FAOP65730.pdf)

On a listed expiry date the historical reader uses the second rolling contract. On other days it uses the first. Both legs must trade at the reference minute, have valid closing prices inside their candle ranges, share a numerical ATM strike and have positive reported IV. The dated expiry evidence in `scripts/chart-expiries.csv` links to NSE expiry-session bhavcopies or identifies archived Upstox expiry lists and dated catalogues. For BANKNIFTY, expiry-session NSE options were matched to the index futures expiry to distinguish monthlies from former weeklies. The dashboard does not cap, smooth or interpolate observed IV.

During trading, both companion tables use the selected expiry’s timestamped broker ATM IV and the latest eligible completed daily HV. The distribution compares current IV and IV minus HV30 with up to two years of prior front-expiry closing observations. Each historical spread uses observed closing IV and HV from the same session. Each HV row compares its completed daily reading with earlier HV observations. Repeated intraday quotes update the reading, percentile and Z-score against the same prior sample. After the session closes, the distribution shows dated closing readings.

Run `python scripts/dhan_chart_history.py ARCHIVE_DIR SOURCE_INVENTORY.json chart.json` to reproduce the frozen private daily aggregate. Pages reads the Drive `file_id` and `sha256` together from the JSON repository variable `ATM_CHART_PIN`. For a local archive build provide `ATM_CHART_SEED_PATH` and `ATM_CHART_SHA256`. Old checkpoints without the new series cannot supply historical IV.


### Expiry handoff on the dashboard

The research selector, KPIs, smile, and term comparisons cover listed weekly and monthly dates in the current, next, and far contract months. The current expiry stays selectable until its expiry cutoff. The 0DTE tab also tracks that contract. The selector can show an exchange closing chain while a live capture is pending. Broker observations beyond the verified exchange calendar remain available, with calendar-dependent forecasts and valuations withheld.

During trading, changing the selected expiry updates IV and spreads in both tables. Until that expiry has a broker IV for the session, the tables show the capture as pending. Daily HV and historical comparisons retain their own observation dates.
