# Custom backtests

The [Backtest tab](https://volatilitylab.in/#backtest) replays recorded NIFTY, BANKNIFTY, SENSEX, FINNIFTY and MIDCPNIFTY sessions. The ledger, metadata, session files, replay engine and research results are in [archive/backtest](../archive/backtest/). Run `node scripts/test_backtest_replay.cjs` to verify the ledger and all session hashes.

The preset ledger uses fixed entry and exit marks. Select **Rule matches only** to filter by the recorded rule verdict. The full ledger download also includes retired structures. Custom replays check each session’s SHA-256 before calculating results.

## Dashboard controls

Select **Make my own rules**, choose S1 or S2, or evaluate both separately. Set the session range and IST clocks, then **Run backtest**. Editing a rule invalidates the displayed custom result until the next run.

Entry conditions include weekday, calendar DTE, captured ATM IV, prior-close HV10/HV30, IV–HV spreads, IV/HV30, captured 25-delta risk reversal/butterfly, spot change from the previous close, absolute structure delta, minimum leg OI and maximum leg bid/ask spread. Enabled numeric conditions can use AND or OR. Missing metrics fail their condition; a spread requires a timestamped fresh book.

Exit conditions include a mandatory clock exit and optional stop loss, profit target, trailing stop, maximum holding time, absolute spot move and ATM IV change. Monetary limits are rupees per strategy lot and use net liquidation P&L after estimated charges and slippage. Both research presets use their existing fixed strike offsets and ratios.

## Broker coverage before the five-cycle audit

On 30 November 2026 the Dhan staging folder held 39 of the planned 61 option ZIPs for each index. Those counts describe packaged windows. In the published 2021 and partial 2022 coverage reports, both years have zero verified expiry links and no order books. Their observed IVs can support rolling-series studies. A fixed-contract trade also needs the listed expiry, entry strike and prices for that contract through exit.

| Strategy | Decision | Evidence required for the research rule |
|---|---|---|
| S1 · VRP condor | Keep on covered Upstox sessions | Prior-close HV30, ATM IV and observed deltas for the short 25Δ and long 10Δ legs on both sides. Positional exits require the same four contracts across sessions. The dashboard preset uses fixed offsets. |
| S2 · Cheap-IV ATM straddle | Keep | Both ATM leg IVs, prior-close HV30, a verified front expiry in the DTE band and both original legs through exit. One NIFTY entry on 19 November had sized books for the 15:15 control. A missing 09:47 observation left the stop/target variant unresolved. |
| S3 · Post-event crush | Remove | The broker files inspected do not establish which catalyst had occurred and was known at entry. An IV spike alone cannot identify the event. |
| S4 · Skew put vertical | Keep on covered Upstox sessions | Both sides of the observed IV/delta surface for the 25Δ skew signal, prior-close HV30, and books on the 25Δ and 10Δ puts. The dashboard's historical four-leg ratio structure has a different payoff. |
| S5 · Intraday iron butterfly | Keep as a historical comparison | The frozen VRP/DTE rule needs ATM IV, prior-close HV30 and four fixed option legs. The older archive recorded 11 filter matches. The rule remains outside the Step 1 candidate families. |
| S6 · Synthetic basis | Remove | The published option basket omits the futures hedge. A basis replay requires a specified futures contract, direction, size and exit, with contemporaneous expiry-matched books. A futures reference price alone cannot price the trade. |

The historical Dhan option responses inspected for both indices contain minute OHLC, volume, OI, strike, spot and IV. They provide a rolling expiry selector and no broker delta or sized bid/ask. In the Dhan pilot on 19 November, NIFTY's weekly ATM selector returned 25,150 at 09:25 IST and 25,500 at 15:15. Following that selector to the close would price a different straddle. Use completed bars only after minute end. If expiry identity, an original leg or a required exit observation is missing, record the gap.

In the private Upstox archive, the 09:20 captures inspected through 30 November contained 11 openings per index where the center S1 and S4 baskets could be selected at observed deltas with sufficient entry-side size. This count applies before the entry filters and exit checks. The Step 1 replay through 23 November had zero verified holdout closes under the three candidates' own rules. Dhan's additional dates extend executable coverage only where fixed contracts and timestamped, sized books can also be verified. The browser replay uses exported Upstox captures.

The private `Historical Data` Drive folder contains the annual `2021-coverage.json` and `2022-coverage.json` in the combined broker history folder, the Dhan staging folder's November pilot CSV and first monthly window ZIPs for both indices, and the private Upstox snapshots at 09:20 on 13 November and 09:25 on 19 November.

The five-cycle audit supersedes the initial broker-coverage dispositions above. The original S4 payoff and S5 fly are retired from active presets. The prospective entry cutoff for all four earlier paper candidates is 1 December 2026, inclusive. The historical comparison and recorded trades retain their original identities. [Five-cycle audit](five-cycle-alpha-audit.md)

## Replay conventions

- The first qualifying captured point in the inclusive entry-minute window fixes the legs and strikes. One entry per structure per session; no re-entry or overnight holding.
- The dataset selects the nearest listed expiry with at least two calendar days remaining at the first usable capture. It does not provide expiry-day strategies or a selectable expiry curve.
- Every exit uses the first subsequent complete observed mark that triggers a rule. It does not infer intrabar threshold touches or fill at the stop/target price. A gap can produce overshoot.
- The clock/holding deadline accepts the first complete mark at or after the deadline, up to five minutes late. Otherwise the trade is unresolved and excluded from closed-trade statistics, with a visible count and reason. This exclusion can bias results: inspect coverage before comparing strategies.
- Prices come from recorded Upstox LTP or Dhan traded one-minute closes. They are research marks. Slippage is adverse on both entry and exit, in 0.05-point ticks per leg. Broker/statutory costs use the repository's dated charge model, with brokerage per leg order rather than per lot. Order splitting/freeze limits are not simulated.
- Only captured IV/Greeks supply entry metrics. No historical IV is manufactured. HV uses completed closes strictly before the session. RR25/BF25 interpolate captured delta/IV pairs; they are derived metrics, not additional historical observations.
- Capital is a scenario-margin proxy. Maximum daily allocation conservatively sums all selected structures for that day, including trades that may not overlap. Drawdown follows closed-trade equity, not continuous portfolio marks. Profit factor uses net wins/net losses.

## Publishing captured sessions

Use a scratch directory for each batch. Both commands below take the same private source and prior-close file. For the secondary collector, use `--indices SENSEX FINNIFTY MIDCPNIFTY --research index-research.json` in place of `--candles daily-candle-history.json`.

```sh
python scripts/build_replay_data.py --archive CAPTURES --output batch/replay --candles daily-candle-history.json
python scripts/rebuild_backtest_archive.py CAPTURES --out batch/ledger.json --candles daily-candle-history.json
python scripts/merge_backtest_batch.py batch/replay batch/ledger.json
node scripts/test_backtest_replay.cjs
```

The historical Dhan archive records rolling ATM calls and puts. Its importer verifies the source request and checksum, matches traded sides by minute and strike, and dates each price at the close of its candle. The expiry must match the selected series and the lot must appear in a prior exchange report. These three indices support the ATM long straddle. If the original strike disappears, a trade can close only if that exact strike returns within the exit window. A single day's recorded hours can also be replayed from the Backtest tab.

```sh
python scripts/build_dhan_backtest_archive.py --archive DHAN_BUNDLES --masters archive/backtest/dhan-lot-masters.json --research index-research.json --output history/replay
python scripts/rebuild_backtest_archive.py --replay-candles history/replay --indices SENSEX FINNIFTY MIDCPNIFTY --research index-research.json --out history/ledger.json
python scripts/merge_backtest_batch.py history/replay history/ledger.json
```

Archived preset entry uses its first complete mark within ten minutes of the preset time. The fixed exit uses the last complete mark between 15:10 and 15:15:59 IST. Custom deadlines follow the separate forward-looking clock rule above. The older prices view shows daily index closes, recorded ATM IV and paired prices when available. SENSEX costs use the dated BSE options rate. [Upstox charge schedules](https://upstox.com/brokerage-charges/).
