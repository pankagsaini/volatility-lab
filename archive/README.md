# Data catalog

[Browse recorded sessions by trading date and index](sessions.md)

For the 17 December 2026 session, see the [reconciliation and data limitations](incidents/2026-12-17.md) before using expiry IV or trade evidence.

The date index is generated from the baseline manifest. Run `python scripts/session_index.py --write` after an approved baseline change. Existing CI checks that every file matches its recorded SHA-256, that each index and date appears only once, and that the index is current. Private daily captures remain in Drive.

## Find a recorded trading session

1. Find the date and index in the [baseline manifest](backtest/replay/manifest.json) or the [incremental manifest](https://github.com/pankagsaini/volatility-lab/blob/backtest-session-data/replay/manifest.json). These describe the frozen research archive.
2. Check the recorded expiries. For sessions with coverage receipts, `coverage` summarizes the index and `coverageByExpiry` summarizes each contract expiry. A recovered candle establishes a minute price. A two-sided book for a particular strike requires its own quote evidence.
3. Check the session bytes against the recorded SHA-256 before use. Current sessions remain in private Drive.

## Where data belongs

| Collection | Location and purpose |
| --- | --- |
| Baseline custom Backtest data | [backtest/](backtest/) holds the checked-in replay manifest, index/day files, historical prices and dated contract inputs. The replay engine also lives here. |
| Ongoing capture checks | The [session-data branch](https://github.com/pankagsaini/volatility-lab/tree/backtest-session-data) holds both collectors’ import receipts for gap recovery. |
| Live website data | [Website source](../docs/) contains the desk and bundled snapshots. [Pages](../.github/workflows/pages.yml) assembles the public release and refreshes the market data. Use the [published checksums](https://volatilitylab.in/release.sha256) to identify the files served by the website. |
| Python reference data | [Packaged data](../volatility_lab/data/) supplies the local runtime with dated inputs, fee schedules and reference snapshots. |
| Historical research evidence | [Alpha study](research/alpha/) contains experiment outputs and holdout results. [Freeze study](research/freeze/) contains policy decisions, closed rows, source hashes and stress results. Their assumptions are recorded in the [study reports](../handbook/reviews/README.md). |
| Private source data | Raw broker responses, Drive captures and the private combined database remain in their respective stores. See [broker history](../handbook/broker-history.md) and the [collector runbook](../handbook/operations.md). |

The historical [ledger](backtest/ledger.json) records earlier research simulations. The public website has retired Backtest and Paper Trading. [Custom backtests](../handbook/custom-backtests.md) describes the earlier research workflow.
