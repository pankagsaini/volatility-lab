# Dashboard data audit, 7 December 2026

The audit covered the four Research tabs for each of the five indices and both Backtest sources. Both Google collector accounts were verified. During the market session, the two collectors were updating and each index had a positive call and put IV at the front ATM strike. The latest completed session was Friday, 4 December.

## Research

| Tab | Evidence and outcome |
| --- | --- |
| Volatility | All five front-expiry charts and distribution tables loaded. Realized volatility used the 4 December close. The first-load status now identifies a saved capture as dated, and a listing without an option capture can show the eligible historical close. |
| Term structure | At midday the primary feed had paired ATM IV for 7 of 7 NIFTY and 3 of 3 BANKNIFTY expiries. The secondary feed had 4 of 9 SENSEX, 1 of 3 FINNIFTY and 1 of 3 MIDCPNIFTY. The rows identify a missing ATM call, put or both. All five forecast sets were trained through 4 December. |
| Smile | Strike tables populated for all five front expiries. A missing ATM leg on a farther expiry is reported separately from the available strike observations. A missing IV stays missing. |
| Expiry day (0DTE) | All five indices correctly showed no 7 December expiry during the review. Regression fixtures exercise the active state. Its clock now identifies the capture time, recorded index prints can populate the settlement window without paired option books, and call/put open interest can display when model gamma is unavailable. |

## Replay and publication

| Index | Recorded sessions through 4 December | Rolling windows visible during the audit | Latest rolling observation |
| --- | ---: | ---: | --- |
| NIFTY | 32 | 61 | 26 November |
| BANKNIFTY | 32 | 61 | 26 November |
| SENSEX | 248 | 26 | 4 December |
| FINNIFTY | 239 | 38 | 4 December |
| MIDCPNIFTY | 248 | 38 | 4 December |

Recorded chains and rolling options both completed a one-day NIFTY replay. Each archive has a separate coverage boundary. Older daily prices now load independently of the recorded-session manifest. A rolling catalogue update advances untouched dates and flags results whose source windows have changed.

A fresh visit can use a verified, dated secondary snapshot when the collector is unreachable. Partial updates retry individual missing indices, including when subsequent polls return unchanged. A newer capture for one index keeps precedence over an older fallback. Release checks include the secondary snapshot artifact.

On 4 December each primary index had 380 of 386 captured minutes and 379 minutes with two-sided books. Each secondary index had 368 captured minutes through 15:22 IST. The remaining 18 minutes have historical candles. Exchange closing prices are available for all five indices, while the secondary closing broker IV and books for those minutes remain unavailable. [Recorded coverage gaps](../../archive/backtest/acknowledged-capture-gaps.json)
