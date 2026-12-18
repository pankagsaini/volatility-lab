# Archived backtest methodology

The public Backtest workspace has been retired. These rules describe historical studies only.

The default **Rolling options** workspace uses completed Dhan windows from Pankaj1’s historical Drive for all five indices. Choose the index, dates and trade, then select **Run rolling backtest**. The page checks the catalogue again on each run. **Recorded chains** opens the separate custom-leg replay.

After the downloader saves its window checksum and progress receipt, it requests a sync. An hourly reconciliation also picks up missed notifications. The sync matches secondary ZIPs to Drive checksums and primary ZIPs to the offline integrity report. It builds private, checksum-verified packs keyed by expiry series, then updates the private catalogue. An index with a missing or invalid close receipt stays unavailable until verification succeeds.

Each run uses one archive generation. This identifier covers the source receipts, underlying closes, option packs, reader calendar and calculation version. The page rejects mismatched responses and clears previous results when the catalogue changes. Run the backtest again after a change. Keep the exported CSV with its generation and calculation version. A saved identifier lets you compare runs but cannot retrieve an older catalogue.

## Rolling short premium

Sell one front-expiry call and one put. A straddle sells both at the strike nearest the signal-minute index close. A strangle sells equally spaced OTM strikes. Strike distances are listed grid steps (NIFTY and FINNIFTY 50, BANKNIFTY and SENSEX 100, MIDCPNIFTY 25); every fill must have a recorded price at the actual numeric strike. Choose weekly or monthly for NIFTY and SENSEX; the other indices use monthly. Each trade opens and closes on one session, holding the same cycle, expiry rank, side and numeric strike. The broker ZIP does not supply an absolute expiry date or native contract ID. An expiry-rank replay across days would need stronger contract identification.

By default the date range covers the latest 30 calendar days available for the selected series. The signal fixes the two short strikes. Entry uses the following completed minute and exit uses the scheduled close. Both prices require a positive-volume observation. Missing entry or exit prices remain visible in the results. To construct a spread with long legs at entry, use Recorded chains.

The optional HV30 filter uses the sample standard deviation of 30 log returns from 31 consecutive prior session closes, annualized with 245 trading days. The sync supplies the historical underlying closes from the verified index-candle archive for this lookback. The spread uses the mean of the signal-minute ATM call and put broker IVs (percent) minus HV30, in percentage points. This is a broker-native IV study. Results are in premium points per unit after user-selected adverse slippage, before brokerage and taxes. Minute closes model execution; they do not establish that all legs could trade together at those prices. Results include each leg's strike and fill time, missing-data reasons and a CSV. Portfolio totals and win rates require complete outcomes for the selected period.

With an entry filter active, the browser checks the same unfiltered session rows twice. It applies only prior HV30 and signal-time IV information to the filtered arm. Each arm counts missing sessions separately. A missing input or unpriced trade prevents a full-period comparison when it could affect either arm. The export includes the unfiltered result on the same date.

Maximum drawdown uses cumulative P&L at trade closes from a starting balance of zero. Slippage is deducted on both shorts at entry and exit. Divide positive remaining points by four times the number of closed pairs for the extra average cost per fill that would consume the result. Brokerage, taxes and fill probability are outside this estimate. Recorded chains shows its estimated rupee costs, performance and, for a complete sample of multiple trades, its cumulative result above the ledger.

## Recorded chains

The public archive updates automatically from both private collectors. GitHub Actions checks the NFO and BFO session times every day, including special weekend sessions. The first scheduled check runs at 16:47 IST. Later checks at 18:47, 21:47 and 02:47 pick up delayed files or exchange closes. GitHub may delay the start of a scheduled job.

The capture health check also runs on its own schedule and after website publishing or rolling Drive sync. From 17:15 IST (later on special sessions), it checks both import receipts for the latest completed session. If an index is absent, it starts a dated import. If only native minutes are missing, it checks for a missed Upstox recovery, including a historical pass the following morning. Active runs and recent attempts suppress duplicate dispatches. [Capture health runs](https://github.com/pankagsaini/volatility-lab/actions/workflows/capture-health.yml)

Each import verifies source checksums and preserves previously published observations. The importer uploads new or revised public session files to a monthly GitHub release under their SHA-256 digest. It downloads and verifies the original data before committing a small pointer to `backtest-session-data`. Pages includes the most recent session for each index. The Backtest tab can also read older Git sessions and release assets, and verifies each session against the published digest. An incomplete session retains its recorded prices and gaps. [Archive update runs](https://github.com/pankagsaini/volatility-lab/actions/workflows/session-archive.yml)

The Backtest tab separates recording coverage from your strategy’s results. A book minute can have a two-sided quote at any strike. A candle-only minute has a recovered close without a native capture. Unresolved minutes have neither. Where the archive records both legs at the moving ATM strike, the summary counts snapshots with recent trades on both sides and snapshots with synchronized one-lot books. Multiple snapshots can fall in a single minute. The 09:22 figure counts recordings with at least one recent ATM trade on each side at that time.

Run the strategy to check the exact legs and prices. Eligible days exclude entry windows outside trading hours and dates after a chosen expiry. Days with no qualifying entry are separate from days with missing evidence. The entry count includes trades that opened and lacked an exit. Treat results from completed trades as a partial sample whenever an eligible day is incomplete. The CSV records the requested expiry, day eligibility, archive revision and recording digest when available.

In **Backtest → Recorded chains**, choose an index and build the legs manually with **Add an option**, or select a leg template and choose **Replace legs with template**. Templates replace only the legs. You can edit the side, call or put, quantity, strike rule and optional stop for each leg. An offset of zero selects the nearest strike. The other strike rules use an exact strike, target premium or absolute delta. Set the dates and times, then select **Run my backtest**. **Saved setups on this device** stores the legs, dates, expiry, pricing and rules in this browser.

The short ATM straddle template with a 25% stop sells one call and one put. Each leg closes at the first observed premium that breaches its own adverse-move threshold from the simulated entry fill. The remaining leg can continue to its stop or scheduled exit. Gaps that could conceal a stop leave the outcome unresolved. Under **More settings**, slippage can be a number of ₹0.05 ticks or a percentage of each option’s observed premium. The replay applies slippage against the trade at both entry and exit and estimates fees on the resulting fills.

Use **Entry conditions** to test the Lab’s recorded ATM IV, prior-close HV10 or HV30, IV minus HV, IV/HV ratio, 25-delta risk reversal or butterfly, days to expiry, spot change, net delta, open interest or bid/ask spread. **Compare with entry conditions switched off** uses the same recordings, dates, leg selection rules and exit settings for both runs. Removing the conditions can change the entry minute and strikes. The comparison reports closed trades, days without an entry and days with incomplete data. A difference in net P&L requires complete outcomes in both runs.

Under **See trades, costs and skipped days**, group by calendar month or weekday. Open **Entry readings** on a trade to see the recorded inputs and the date of its historical volatility estimate. The CSV includes those readings, the chosen slippage unit and amount, and reasons for skipped days.

Premium and delta rules use the closest priced strike in the recorded entry chain. An exact match qualifies. Otherwise, the recorded values must span the target. Ties go to the strike nearest ATM, then the lower strike. The replay holds the chosen contract through exit. When two legs resolve to the same option, the result flags the overlap.

Backtest automatically uses each trading day's archived default expiry. To choose a specific contract, open **More settings → Expiry**. The list shows expiries with recorded option prices on at least one matching day for the selected index, date range and weekday. If a change removes your chosen expiry from the list, the selector returns to Automatic. Days within the range that lack a chosen contract are flagged in the results.

The default dates and times are the latest recorded day and its observed hours for that index. Under **More settings** you can choose a wider entry window, filter entry metrics, change position size and slippage or set exits. Entries require recorded prices for every option. The engine holds the same strikes and expiry until exit. A time exit needs a complete mark at the deadline or within five minutes after it, before the verified contract cutoff. If slippage brings a simulated sale price to zero or below, the replay flags an incomplete entry or an unresolved exit. Unclosed trades and skipped days are listed with reasons.

Net results use recorded marks less estimated brokerage, statutory charges and selected slippage. Volatility uses 245 trading days per year. Dhan historical minutes record the rolling ATM strike and only include traded, paired calls and puts. A chosen offset or fixed strike can have missing marks. See **Available recordings** for coverage and older daily index and option readings.

The default uses a recorded option trade at most two minutes old at the observation time, or a completed traded one-minute candle. Both modes model prices and estimated costs. A fresh quote for a contract can carry an older last-traded price. The default checks the trade timestamp at strike selection, entry and exit. **More settings → Backtest prices → Historical marks** lets you study older observations with unknown trade times. The result and CSV identify the selected mode.

Under **More settings**, stops, targets and trailing stops can use rupees per strategy lot or a percentage of the combined net entry premium, including simulated entry slippage and excluding fees. For example, a position that receives ₹2,000 at entry has a ₹500 net profit target at 25%. Either a credit or a debit can set the percentage base. A zero net premium leaves percentage-based exits undefined.

Open **See trades, costs and skipped days** to review each exit reason. Completed runs show average net P&L, the largest peak-to-trough drop in cumulative P&L measured at trade closes, and profit factor (winning net P&L divided by absolute losing net P&L). Incomplete runs withhold these totals. The CSV includes the reason for each skipped day, including runs with zero completed trades.

The original archived ledger and the research audit remain available in [the repository archive](../archive/backtest/). The interactive tab uses the positions you build.

## Reading exposure, stress and stops

In **Recorded chains**, expand a trade to see each short side's spot notional and the signed delta notional. A short call and a short put can offset in delta while both retain substantial exposure. Enter reference equity to express these amounts as percentages. Equity is a comparison for one trade. It does not aggregate simultaneous positions, estimate broker margin or enforce a loss limit.

The 15 entry scenarios move spot by −10%, −5%, 0%, +5% or +10% and each leg's IV by 0, 10 or 20 percentage points. The desk subtracts the original model value from the shocked model value at the same instant. It keeps time, rate and dividend yield fixed. Costs, time decay, jumps in spreads and changing skew are outside this calculation. Missing dated inputs leave the grid unavailable.

The stop comparison separates the trigger from later marks, traded closes and sized exit quotes. A later snapshot can repeat an old trade. The comparison leaves the original modeled exit in replay P&L. **Rolling options** holds two short legs at the original strikes and reports exposure per unit. Use **Recorded chains** for custom combinations of long and short legs.

## Does wing repricing help forecast the next half hour?

Run these two checks separately with local archives. Keep session exports private.

```sh
python scripts/research/wing_divergence.py --packs /path/to/verified-rolling-replay-v1 --sessions dhan-sessions.csv
python scripts/research/wing_divergence.py --replay archive/backtest/replay --sessions upstox-sessions.csv
```

Lock the ATM pair and wings at 09:45 IST. At 10:00, subtract the log change in the straddle price from the log change in the wing pair price. The rolling study uses two strike steps on either side and traded closes. Recorded chains use the nearest bracketed 20-delta wings and synchronized one-lot quote midpoints. Neither measure isolates IV changes from spot movement or time decay.

The target is the sum of 30 squared one-minute log spot returns through 10:30. All 31 spot levels are required. Compare a linear forecast using current ATM IV squared with two extensions, one adding the price divergence and one adding only its positive sign. Fit each index separately through November and score the following December–November year, ending in 2024, 2025 or 2026. Each fit needs 252 observations spanning at least 700 days to the cutoff. Resample held-out calendar weeks 2,000 times to estimate uncertainty in paired mean absolute error reductions. Positive values indicate improvement. Sparse coverage, changing expiry cycles and the lack of a dated Dhan expiry limit interpretation.

## Reproduce the paired exit and adjustment studies

The Course reports the paired results and links to aggregate JSON for each index. All times below are IST. The research runs offline once the packs, listing evidence and recordings are present.

```sh
python -m scripts.research.paired_exits ROLLING_PACKS dated-lots.csv RESULTS
python -m scripts.research.recorded_study_inputs RESULTS/manifest.json RESULTS/replay LOCAL_REPLAY_CACHE
python -m scripts.research.recorded_adjustments RESULTS
```

Use the rolling pack directory containing `catalog.json`. The exit study reads one listing row per symbol, cycle and trading date from the CSV. Columns are `symbol,cycle,day,expiry,lot,listing_day,range_check`. Prior dated exchange listings supply the expected expiry and lot. Dhan's rolling candles do not identify the expiry independently. The adjustment study takes its contract and lot from each dated recording. For exact reproduction, use the replay manifest in the study download. The input helper verifies each recording against the SHA-256 in that manifest.

**Rolling exits.** Select ATM at 10:00, enter both fixed strikes at the 10:01 traded closes, and close at 15:15. Both alternatives trigger a stop when the combined premium doubles. One also takes profit when the combined premium halves. A trigger uses the next minute's traded closes. A missing intervening minute makes that arm incomplete. The report compares only sessions where both arms resolve and dated costs are available. The evaluation covers December 2023 through November 2026, with separate index/cycle, year and slippage breakdowns. The 95% interval resamples whole calendar weeks within each index and cycle. Minute closes are price proxies and can miss intraminute moves.

**Recorded adjustments.** Begin with the same one-lot ATM straddle in the earliest recorded unexpired contract. Monitor its combined short delta from 10:02. At its first absolute reading above 0.20, compare holding, closing, rolling the less challenged leg inward to reduce absolute delta, and re-centering both legs at the observed ATM. Any change uses the next minute's capture, with at most one adjustment. For the bid/ask comparison each fill requires sufficient displayed quantity, fresh quotes after the decision and at most five seconds between the leg books. The `common_cohort` contains only triggered sessions with all four outcomes. Captured last-price comparisons are reported separately. Results include dated charges and one, two or five adverse ticks per fill.

## Publishing captured sessions

Use a scratch directory for each batch. Both commands below take the same private source and prior-close file. For the secondary collector, use `--indices SENSEX FINNIFTY MIDCPNIFTY --research index-research.json` in place of `--candles daily-candle-history.json`.

```sh
python scripts/build_replay_data.py --archive CAPTURES --output batch/replay --candles daily-candle-history.json
python scripts/rebuild_backtest_archive.py CAPTURES --out batch/ledger.json --candles daily-candle-history.json
python scripts/merge_backtest_batch.py batch/replay batch/ledger.json
node tests/browser/test_backtest_replay.cjs
```

The historical Dhan archive records rolling ATM calls and puts. Its importer verifies the source request and checksum, matches traded sides by minute and strike, and dates each price at the close of its candle. The expiry must match the selected series and the lot must appear in a prior exchange report. The intraday option prices available for historical custom positions depend on the recorded strikes. If the original strike disappears, a trade can close only if that exact strike returns within the exit window. A single day's recorded hours can also be replayed from the Backtest tab.

```sh
python scripts/build_dhan_backtest_archive.py --archive DHAN_BUNDLES --masters archive/backtest/dhan-lot-masters.json --research index-research.json --output history/replay
python scripts/rebuild_backtest_archive.py --replay-candles history/replay --indices SENSEX FINNIFTY MIDCPNIFTY --research index-research.json --out history/ledger.json
python scripts/merge_backtest_batch.py history/replay history/ledger.json
```

Archived preset entry uses its first complete mark within ten minutes of the preset time. The fixed exit uses the last complete mark between 15:10 and 15:15:59 IST. Custom deadlines follow the separate forward-looking clock rule above. The older prices view shows daily index closes, recorded ATM IV and paired prices when available. SENSEX costs use the dated BSE options rate. [Upstox charge schedules](https://upstox.com/brokerage-charges/).

### Recovery after a missed live capture

After each five-index archive run, the candle recovery job reads its completed-session coverage receipts. For a missing native minute it requests the underlying and the dated options identified in neighbouring captures. Upstox serves a day at a time per instrument. The job keeps only candles whose **start minute** matches the gap and records the broker's OHLC, volume and open interest. The close becomes observable at the end of the minute. A zero-volume candle is retained as reported and supplies no evidence of a trade.

The job saves `SYMBOL-YYYY-MM-DD.json.gz` in the `upstox-gap-candles` folder inside the project’s Google Drive staging folder. Each compressed JSON file records the requested times, contract identities, returned bars and confirmed missing bars. A successful response missing a requested minute on the session date gets a second check against historical data on a later date. Subsequent runs skip settled requests and resume pending work. Post-close recovery checks the index and options expiring after the current Indian calendar date, with nearer expiries first. It skips expired contracts in existing checkpoints too. A skipped minute is recorded separately from a broker-confirmed empty minute. Previously saved candles are retained.

Historical recovery waits until 07:15 IST the next day and defers new historical passes from 08:30 to 16:30 IST. It requires dated index candles before checking that index's options. An entirely empty historical option response stays pending for at least 30 minutes and needs a second check with available index history. The 16 and 17 December 2026 overnight passes are rechecked once for premature empty results. Saved candles and expired-contract exclusions are preserved.

A run can reach its 1,650-request limit with instruments left to check. The capture health check looks for a dated completion receipt tied to the source inventories. It can resume an unfinished intraday pass after five minutes and historical work after 30 minutes. Recovery saves the affected indices first, then processes their options. It reserves up to 1,650 requests per recent run against a rolling 1,880-request ceiling over 30 minutes. When the remaining allowance runs out, the workers wait for capacity. A failed attempt has a two-hour cooldown. Only the receipt identifier is saved as a workflow artifact. The candle data stays in Drive.

An import flags new or wider gaps in the live recordings. If a later check finds the same gaps or a subset of them, it lists them in the run summary without repeating the failure. Missing symbols, a complete loss of book coverage, and import or verification errors still fail the run.

The native snapshot and verified-book counts continue to describe the live recordings. The candle archive is available for historical-price research. Historical candles cannot establish the original bid, ask or observed IV.
