# Google Apps Script capture

Active project: https://script.google.com/home/projects/1_nNJrwJaGMmtctFJYhZudef3rCEtRiZRM9fZqn8BHnI-fnAMupLNqk-A/edit
Private archive: https://drive.google.com/drive/folders/1SCNVxgK3WAbEyQDRzbb-t0PsPaq477i1

## Minute snapshot collector

The single one-minute `scheduledCapture` trigger records the configured NIFTY and BANKNIFTY option chains, broker IV and Greeks, spot and futures quotes, and selected timestamped option books. Each minute is stored as a private gzip archive. The Lab reads these files for chart history and replay. The website reads the most recent complete snapshot using the existing web app URL.

Save `Code.gs` in the existing project to update the trigger code. Edit the existing web app deployment and choose a new version to retain its URL. Check `?action=status` for the `minute_snapshots_only` profile, one-minute interval, and both `scheduledCapture` and `scheduledWatchdog`. Existing minute workers check the installation daily. The watchdog checks every 30 minutes and restores a missing minute worker. Running `installIntradaySchedule` reconciles the triggers immediately.

The existing one-minute trigger prepares the instrument catalogue once between six and four minutes before the open if runtime allows. Opening captures still verify the catalogue. A transient transport exception from the initial quote and chain batch can get one retry with at least 15 seconds left in both the minute and the capture budget. Quota and authentication errors never trigger this retry. The archive retains the actual completion time and records the start separately.

Keep the Upstox token in the existing private script properties. Calendar and catalogue reads support regular and special sessions. Capture skips overlapping executions. `LAST_SNAPSHOT_SLOT` and `snapshot_gap` track collector slots; Drive filenames and broker timestamps remain the source for historical verification.

The default 85-minute rolling allowance funds one-minute Upstox captures. The scheduler protects 90 seconds for the scheduled exit and another 90 seconds for the final minute. With the default allowance, ordinary captures pause at 82 minutes of recorded usage. At 15:15 IST they can resume up to 83.5 minutes, and at the final scheduled minute they can use the full 85 minutes. An earlier close moves the first release to 15 minutes before close, bounded by the opening minute. Each reserve is capped at a quarter of any smaller configured budget.

The collector tracks elapsed time for both scheduled triggers, including preparation, calendar checks, paused minutes and failed runs. It keeps the full oldest five-minute bucket of the trailing 24 hours, so usage can take up to five additional minutes to expire. On the first run after migration the collector charges a previous fixed-window total at the latest possible time in that window. The status counter excludes Google platform overhead, final accounting writes and unrelated projects.

A regular 09:15–15:45 session has 391 scheduled slots. An 85-minute allowance averages 13.0 seconds per slot before other overhead. A reserve gives the regular trigger an opportunity to collect a fresh book. Trigger delivery, broker availability, and time spent waiting on Drive can still affect coverage. Verify the exit and closing minutes against archived timestamps and leg quotes. A delayed capture keeps its actual timestamp.

The Pages build runs `scripts/publish_chart_history.py` to rebuild daily ATM IV from completed sessions in the private Drive archive and HV from completed Upstox index candles. Missing IV and missing books remain gaps.
