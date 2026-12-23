# Capture incidents and recovery

## 21 and 22 December 2026

[Snapshot incident #248](https://github.com/pankagsaini/volatility-lab/issues/248) covered two closed sessions. The totals below are from the dated, hash-verified recovery reports. Each index had 391 scheduled minutes per day. A complete minute requires the front IV pair, required chains, reference quotes and option books.

| Index | 21 Dec front pairs | 21 Dec complete | 22 Dec front pairs | 22 Dec complete |
| --- | ---: | ---: | ---: | ---: |
| NIFTY | 315 | 305 | 390 | 390 |
| BANKNIFTY | 391 | 305 | 391 | 391 |
| SENSEX | 391 | 391 | 391 | 391 |
| FINNIFTY | 391 | 391 | 391 | 391 |
| MIDCPNIFTY | 390 | 390 | 391 | 391 |
| Total | 1,878 | 1,782 | 1,954 | 1,954 |

On 21 December the read budget ran out. After the reset, sealed exports and original collector files still left 173 incomplete minutes. These include 77 missing front pairs. At 14:06–14:09 IST NIFTY lacked its front pair and both NIFTY and BANKNIFTY lacked quote evidence. Preserve each exception. An archive readback alone cannot restore a missing observation.

On 22 December all 12 reports referenced the same ten verified archive and desk packs. The 15:25 IST NIFTY pair remained unavailable in every report. The 19 verified alternate chains used across the five indices are recorded by source. Do not use one side alone, a candle or a later quote as a replacement.

The old staging check used the oldest timestamp regardless of the 17 December export boundary. On 22 December the five-day threshold was midnight on 17 December. Only earlier rows or unknown timestamps could have triggered that warning. On 23 December the independent before and after comparison for 17 December found zero eligible staging rows left and preserved all 3,910 permanent IV records. The comparison does not certify or authorize deletion of older data.

## Automation rules

- Keep first occurrences in the owner issue. On a later closed-session check, only one isolated front-pair gap across five indices can move to the recorded exceptions in the private report. Require identical verified pack names, a second authenticated report, matching clocks, complete chains and books, no other findings and no protected opening, exit or closing minute. Keep the minute excluded and print a warning. A later healthy date cannot dismiss another date.
- Allow at most two automatic catch-up dispatches for a given normal close in addition to existing schedules. Persistent broad gaps and read failures stay visible for review. Leave the D1 reserve check and broker throttles in force.
- Check both the first staging timestamp and the first timestamp from the export period for both temporary tables in one query per index. Include protected rows in storage projections. Keep unknown timestamps and overdue eligible rows actionable.
- Progress on a capped historical candle pass has a separate receipt tied to its source inventory. Only a matching successful pass changes the next morning's planned pause into summary information. The watchdog resumes under its original constraints. At 16:30 IST an outstanding historical pass becomes actionable again. A progress receipt never certifies completion.
- Show both trade and sized-book coverage. When 10% to under half of observations have fresh trades, require at least 95% sized books, 95% native minutes and protected exit and closing evidence before reporting low liquidity as information. Extremely sparse trades, malformed counts and missing protection still alert. A quote alone never proves an execution.
