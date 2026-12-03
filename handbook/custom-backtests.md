# Custom backtests

The Backtest archive is retained on GitHub. The ledger and metadata, per-session replay files, replay engine and research results are in [archive/backtest](../archive/backtest/). Run `node scripts/test_backtest_replay.cjs` to verify the ledger and all session hashes.

For a future Backtest-only restore, use the [last dashboard with the archive](https://github.com/pankagsaini/volatility-lab/blob/6984977910e5f9911b0be213ff7b68eacc918a0e/docs/index.html) as the reference for its workspace, controls and renderer. The former `tradeArchive` and `backtestMeta` values are the `rows` and `meta` fields of `ledger.json`.

## Archived dashboard controls

In the archived Backtest workspace, select **Custom entry & exit rules**, choose S1 or S2, or evaluate both separately. Set the session range and IST clocks, then **Run backtest**. Editing any rule invalidates the displayed custom result until it is run again. The preset archive remains a separate fixed-entry/fixed-exit baseline.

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
- Marks are recorded broker LTP, not synchronized executable fills. Slippage is adverse on both entry and exit, in 0.05-point ticks per leg. Broker/statutory costs use the repository's dated charge model, with brokerage per leg order rather than per lot. Order splitting/freeze limits are not simulated.
- Only captured IV/Greeks supply entry metrics. No historical IV is manufactured. HV uses completed closes strictly before the session. RR25/BF25 interpolate captured delta/IV pairs; they are derived metrics, not additional historical observations.
- Capital is a scenario-margin proxy. Maximum daily allocation conservatively sums all selected structures for that day, including trades that may not overlap. Drawdown follows closed-trade equity, not continuous portfolio marks. Profit factor uses net wins/net losses.

## Publishing captured sessions

From a checkout with access to the private broker snapshot archive:

```sh
python scripts/build_replay_data.py --archive "PATH_TO_CAPTURE_ARCHIVE"
node scripts/test_frontend.cjs
```

The exporter writes compact per-index/day JSON and a SHA-256 manifest to the repository archive. Rebuild the captured ledger with the same private sources and validate the result before committing. The public site is built from a separate directory.
