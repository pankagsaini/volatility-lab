# Offline broker IV history

`volatility_lab.storage.unified_history` reads private DuckDB releases and accepted Upstox snapshot documents. Its only inputs are local files and the capture supplied by the caller. Raw vendor values remain in the broker archive.

## Daily observations

Use `daily_surface(symbol, cycle=None, start=None, end=None, db_path=None, calibration_path=None)` with keyword arguments after the symbol. Date bounds are inclusive IST dates. NIFTY defaults to WEEK and also supports MONTH. BANKNIFTY uses MONTH. The first three listed expiries in the chosen cycle represent front, next and far. The monthlies require the dated option and futures listings. Each row belongs to one symbol, cycle, date and provider.

The sample minute starts at 15:15 IST. This fixed clock makes archived and future samples comparable. Missing minutes and sessions outside that clock remain gaps. Earlier calendar years 2021–2022 require an actual observation on a weekday at that clock. For a live capture, use `capture_surface(capture, symbol, cycle=...)`. It requires the chain timestamp and receipt in the sample minute and selects the last observed chain per expiry. The database reader requires an unambiguous day-specific ordinal mapping for native chains.

ATM is the nearest 50-point NIFTY or 100-point BANKNIFTY strike to the reported spot. Exact halfway ties and conflicting centers are ineligible. A Dhan leg must match both its returned strike and signed selector. Each ATM IV is the arithmetic mean of positive CE and PE IV at that strike. For k = 2, 3, 5, the front wing fields use the returned IV at ATM−k PE and ATM+k CE. Skew is put IV minus call IV. Butterfly is mean wing IV minus front ATM IV. Term slope is next ATM IV minus front ATM IV. Annualized IVs are in percent and differences are percentage points. `vrp_points` subtracts a caller-supplied, tenor-aligned annualized RV in percent, subject to its availability timestamp.

The database defaults to `VOLAB_BROKER_HISTORY_DB`, a file or directory of annual `broker_history_YYYY.duckdb` releases. An absent database returns an empty series and requires no DuckDB installation. If multiple versions of a year exist, choose the intended file explicitly. A native front ATM has priority for the whole daily observation. Absent wings or later expiries stay null, preserving the broker and clock of each spread. Dhan rolling rows carry a null fixed expiry. For an identified trade, use `fixed_leg_iv(symbol, expiry, strike, side, minute, as_of=...)`. It preserves the listed identity, requires a closed minute, and accepts historical Dhan only for an independently corroborated expiry. The return value contains side IV and provenance. Execution prices require the separate quote-evidence path.

## Calibration review

Install the pinned private worker requirements for offline analysis. Run this against a database that includes both verified Dhan contract minutes and native Upstox chain IVs.

```sh
python -m volatility_lab.storage.iv_calibration --db /private/overlap.duckdb --start 2026-11-16 --end 2026-11-23
```

The output includes both eligible row counts and exact matches by symbol, expiry, numerical strike, side and minute. Raw differences use Dhan minus Upstox in the units reported by the respective brokers. The median ratio is Dhan / Upstox. A candidate transform `scale * raw_Dhan + offset_pp` is scored separately. Use `--scale` and `--offset-pp` to evaluate a documented convention. Ratios or low residuals alone cannot identify day count or annualization.

Store the complete report and its SHA-256 in a private JSON file. To release Dhan values, a reviewer must add `approvals` keyed by symbol and configure `VOLAB_IV_CALIBRATION` or pass the path explicitly. Each approval requires a reviewer, `reviewed_at`, `archive_available_at` for the specific release, documented `unit_evidence` and `annualization_evidence`, a justified `max_p95_residual_pp`, and the ISO dates `valid_from` and `valid_through`. Timestamps require an explicit offset. The validity interval is bounded by the one-time seed, 2021-11-27 through 2026-11-26. An unsigned report produces native Upstox observations only. A modified report or an invalid approval raises an error.

Acceptance requires at least two matched sessions, two strikes and both sides, and an overall absolute 95th-percentile residual within the reviewer's limit. Only selector groups that independently pass that residual limit over two or more sessions are eligible. These minimum counts are software checks. Reviewers remain responsible for economic representativeness across the declared validity interval, including expiry regimes, volatility levels and changes in vendor methodology. The returned calibration ID binds the report and the approval.

`available_at` gates as-known replay. Direct Upstox captures use the last required receipt. A native daily row reconstructed with the database's day-only ordinal map becomes eligible at the following IST midnight. Dhan becomes available only after bar close, calibration review, and availability of the source archive release. Fixed-contract Dhan also requires the evidence session to have ended. Historic rows can therefore supply a retrospective distribution today while remaining ineligible for a decision originally made before release or review.
