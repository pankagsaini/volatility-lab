# NIFTY prior-range breakout study

Registered 2 December 2026 before fetching the evaluation prices. This is a new directional hypothesis. The S1–S6 holdout and the packaged daily reference histories are excluded. The packaged NIFTY reference starts on 17 October 2016. The five-cycle options study starts in November 2021.

## Locked historical screen

Use NIFTY 50 cash-index daily OHLC for sessions from 1 January 2008 through 31 December 2015, with December 2007 observations for lag initialization only. Use Upstox daily history or the official NSE Indices history for exactly the same index and dates. Compare session dates against independently obtained trading-session evidence; unresolved omissions or conflicting duplicates invalidate the screen. Record source hashes, exact coverage and gaps. Keep the period and parameters fixed after registration.

At the previous close, take direction +1 if that close is strictly above the preceding session's high and −1 if strictly below its low. Otherwise take 0. An equality is neutral. The hypothesis is that breaking the prior range predicts continuation during the following session. For each evaluation session measure its open-to-close return in basis points times the prior direction. Include neutral sessions as zero. Report the mean and the incremental mean after subtracting mean direction times unconditional mean intraday return. This controls for the sample's overall intraday drift.

Use chronological circular moving-block resampling of paired direction and return, blocks of five sessions, 10,000 resamples, NumPy default_rng seed 20261202. The one-sided 95% lower bound is the fifth percentile. Require at least 250 non-neutral sessions and strictly positive lower bounds for both means. Treat annual and side breakdowns as diagnostics only. Stop this candidate after any failed threshold. Do not select an alternative period, horizon or threshold after seeing outcomes.

## Prospective options stage

Only a passing historical screen advances to a fresh paper protocol. The intended expression is one long front-expiry NIFTY ATM call on positive signals or put on negative signals, with prior-close inputs available before entry, fixed strike and expiry, and timed intraday exit. The historical screen measures cash-index direction. It does not measure option premium decay, slippage, charges, fill rate or executable P&L. Freeze the exact option protocol, date range, session exclusions, sizing, entry and exit books, and missing-fill treatment before its first eligible capture. Historical results alone cannot authorize capital.

## Recorded decision

**Retire the candidate.** Across 1,981 sessions, the 605 long and 533 short signals produced a mean signed index return of +3.51 basis points per scheduled session. Its one-sided 95% lower bound was −0.49 bp. The drift-adjusted mean was +3.68 bp with a lower bound of −0.32 bp. Both bounds had to exceed zero. No options stage was opened. This interval is now used for this hypothesis.

The raw Upstox receipt contains 2,000 daily bars, including 19 warm-up sessions. An independent NIFTY 50 date series corroborated 1,970 dates. NSE index-close reports or dated positive-volume exchange bhavcopies corroborated the other 30. The two-source check cannot rule out a date omitted by every source. Prices in the screen are Upstox cash-index OHLC. [Pre-registration](https://github.com/pankagsaini/volatility-lab/commit/ae668de) · [Results and input checksums](alpha-evidence/nifty-prior-range.json) · [Upstox daily candle specification](https://upstox.com/developer/api-documentation/v3/get-historical-candle-data/)

Reproduce with `python scripts/nifty_breakout_study.py --receipts PATH`. An empty directory fetches the original feeds. A populated directory reuses cached receipts. Compare the reported SHA-256 digests when checking a later download.
