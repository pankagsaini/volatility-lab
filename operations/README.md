# Hosted services

Deploy only the service in the approved change. Use the applicable directory's instructions and verify the active version after release.

| Role | Source | Checks |
| --- | --- | --- |
| Upstox capture and D1 recovery | [Private capture Worker](iv-backup/) | [Capture tests](../tests/operations/iv-backup.mjs) |
| Drive export, opening and close checks, alerts | [Continuity Worker](d1-continuity/) | [Continuity tests](../tests/operations/d1-continuity.mjs) |
| Dashboard snapshots | [Publisher and static feed](desk-reader/) | [Publisher tests](../tests/operations/desk-publisher.mjs) |
| Overnight staging retention | [Retention Worker](eod-retention/) | [Retention tests](../tests/operations/eod-retention.mjs) |
| Backup health dispatch | [Scheduler](worker.mjs) · [Configuration](wrangler.toml) | [Scheduler tests](../tests/operations/scheduler.mjs) |
| NIFTY and BANKNIFTY | [Apps Script](../volatility_lab/cloud/apps_script/SETUP.md) | [Collector audit](../tests/browser/test_collector_audit.cjs) |
| SENSEX, FINNIFTY and MIDCPNIFTY | [Apps Script](../volatility_lab/cloud/index_pilot/) | [Pilot tests](../tests/browser/test_index_pilot.cjs) |

[Daily records](../archive/sessions.md) · [Runbook](../handbook/operations.md) · [Workflows](../.github/workflows/)

Keep deployment-only settings and local recovery data out of Git. Before changing an Apps Script project compare every live file, including owner-specific helpers, and preserve its deployment address and trigger list. A push that replaces the full file set can remove files maintained separately.

## Shared scheduler

One UTC cron expression includes the original health starts at minutes 11, 26, 41 and 56. Additional ticks request the existing skew-minute workflow on master at six-minute intervals from 09:17 to 15:47 IST on weekdays. Other ticks skip authorization. There are 288 scheduled invocations per day and at most 66 publication requests. Health uses the original decisions and remains independent of the history result. The existing Actions guard shares 68 weekday slots across all trigger types, including the two later catch-up slots. A dispatch acknowledgment does not prove publication. Check the served timestamps.

Roll out the script before expanding the cron. During rollback restore the original schedule and allow propagation before restoring the previous code. Otherwise the old handler would treat extra ticks as health starts.
