# Secondary-index reliability audit, 3 December 2026

The audit followed SENSEX, FINNIFTY and MIDCPNIFTY individually from the Upstox catalogue and historical index closes to the four public research tabs. The market had closed. The secondary collector had five scheduled pilot slots and zero completed minute captures when checked. All intraday failure, expiry and closing-minute results below came from controlled replays. The daily risk and forecast comparisons used actual closing prices.

## Instrument and publication checks

| Index | Upcoming option expiries on the desk | Front lot | Most common front strike interval | Matched monthly futures | Verified daily risk dates |
|---|---|---:|---:|---:|---:|
| SENSEX | 8, weekly and monthly | 20 | 100 | 3 | 477 |
| FINNIFTY | 3 monthly | 60 | 50 | 3 | 477 |
| MIDCPNIFTY | 3 monthly | 120 | 25 | 3 | 477 |

The dated collector catalogue agreed with the published contract specifications. Each listed future matched its underlying and expiry in the exchange instrument file. SENSEX also had a contract expiring on 3 December. Its forecast dropped out after the close. Contract sizes and spacing in this table are observations for this release. [Upstox contract API](https://upstox.com/developer/api-documentation/get-option-contracts/)

For each index, an independent rolling standard deviation of log returns reproduced all published HV10 and HV30 values within 0.000051 percentage points. Running the production EGARCH model on the historical Drive candles reproduced the 14 published expiry forecasts within 0.00001 percentage points. Each forecast used 750 returns through 3 December. The model labels future years with provisional holidays. The dated exchange session controls admission of live captures.

The deployed rate and each index's 30 November dividend input passed the source checks. The verified dividend yields were 0.89% for SENSEX, 0.86% for FINNIFTY and 0.74% for MIDCPNIFTY. The browser prices from a fresh exact-expiry future first, then a qualified synthetic forward, then spot BSM when its required inputs are eligible. Broker IV retains its own source. [BSE SENSEX factsheet](https://www.bseindices.com/Downloads/Factsheet/Factsheet_BSESENSEX_Nov2026.pdf) · [Nifty Financial Services factsheet](https://www.niftyindices.com/Factsheet/ind_Nifty_Financial_Services.pdf) · [Nifty Midcap Select factsheet](https://www.niftyindices.com/Factsheet/Factsheet_NiftyMidcapSelect.pdf)

## Findings and repairs

| Failure reproduced or identified in the previous implementation | Repair and verification |
|---|---|
| The collector kept the morning’s expiring contracts in its request list through the segment close. A rejected chain response or stale index quote could suppress all three desks. | The collector drops expired contracts at their cutoff and publishes each index only when its active chains and fresh spot are present. Replays exercise a failing FINNIFTY chain, healthy SENSEX and MIDCPNIFTY observations, and recovery on the following minute. |
| One common session clock could mislabel the earlier exchange close or miss the later one. | BFO and NFO retain separate session windows and closing marks. Tests exercise unequal closes. An exchange close that differs from the model calendar can retain its observed IV, with the corresponding reconstruction withheld. |
| A fresh spot event arriving after the chain response could disqualify a valid closing observation. | Both events must fall in the actual closing minute. Each must precede its own receipt. Tests for all three indices admit that ordering and reject a quote stamped after its receipt. |
| All three displays shared one freshness stamp. One malformed research entry could suppress the other two. An old chain could also hide a newly listed expiry. | The desk tracks the last accepted quote per index, can recover a dated observation by index, and validates research entries individually. Newer listings can add expiry rows before quotes arrive. Browser fixtures cover partial data, corrupt input and all four tabs. |
| A newly checked rate or dividend could be applied to an earlier snapshot. The order in which the pricing inputs and option snapshot arrived could affect BSM availability. | The secondary desk gates the source checks against capture time and re-evaluates eligible rows when their research inputs arrive. Exact-expiry, spread-boundary, missing-input and broker-IV regressions still pass. |
| One unreadable research mark could block subsequent dates. The close cache could reuse older calculations after a historical correction when the row count and latest timestamp matched. | Each mark retries independently. Historical reconstructions check training fingerprints. Publication commits each index after its tables succeed, and Pages can recover the last master publication from a separate checkpoint. |
| The runtime counter reset at a fixed boundary even if expensive captures in the preceding 24 hours still counted. A saved “enabled” flag could outlive the minute trigger. | The secondary collector retains conservative 15-minute accounting buckets, reserves runtime for each upcoming protected minute, and checks the installed trigger when reporting enabled status. Google's own quota and actual capture latency still govern achieved cadence. |

## Forecast performance against subsequently realized volatility

Mean absolute error in annualized volatility percentage points. Smaller values indicate closer forecasts.

| Index | 5 sessions, EGARCH | 5 sessions, prior HV30 | 20 sessions, EGARCH | 20 sessions, prior HV30 |
|---|---:|---:|---:|---:|
| SENSEX | 5.18 | 6.49 | 4.49 | 6.17 |
| FINNIFTY | 6.97 | 8.52 | 5.62 | 7.74 |
| MIDCPNIFTY | 5.00 | 6.51 | 5.20 | 6.64 |

The replay fitted the production model at ten origins spaced 20 exchange sessions apart, from 10 February to 4 November 2026. At each origin it used only closes available through that session. The realized target was the square root of the mean of the following 5 or 20 squared log returns, annualized with 245 sessions. The HV30 comparator used the prior 30 completed returns. Each horizon had ten non-overlapping outcome windows per index. These are session-horizon tests. Historical option-expiry accuracy and performance in other regimes need additional observations.

Run `python scripts/audit_index_reliability.py SYMBOL --through 2026-12-03 --archive PATH_TO_INDEX_EXPANSION` once per index. The script compares HV with the public artifact and reproduces its forecast values when the publication's training date matches the requested session.

## Live verification boundary

The four existing tabs were exercised in Chrome with real daily publications, plus controlled option snapshots for the expiry, missing-book and outage paths. The OIData expiry-day benchmark pertains to NIFTY. Historical IV and close comparisons require genuine eligible observations. IV-minus-model statistics also require a verified compatible IV variance convention. Missing observations remain gaps.

The 4 December pilot is scheduled for 09:16 through 09:20 IST. Only a market session can establish actual successful writes to the second Drive, update latency, eligible 15:15 and close samples, and the proportion of minutes collected before the runtime budget is exhausted.
