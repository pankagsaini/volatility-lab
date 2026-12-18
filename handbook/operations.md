# Operator runbook

Run `python -m volatility_lab --health` for local JSON diagnostics. Exit 0 means every check passed, 1 means missing, partial or stale inputs, and 2 means an invalid input, unreadable database or invalid configuration. The command inspects the configured store without creating it. Snapshot age describes the most recent saved capture and can exceed two minutes between sessions. Check the public capture timestamp on volatilitylab.in separately.

| Condition | Action |
| --- | --- |
| New workstation reports missing data | Run `python -c "from volatility_lab.storage.references import initialize_references; from volatility_lab.runtime.settings import data_dir; initialize_references(data_dir())"` to initialize dated reference files. Select an existing archive with `VOL_LAB_ARCHIVE_DIR` to import recorded captures. |
| Earlier capture gap | Keep the missing interval blank. Check that subsequent complete snapshots arrive and the broker timestamps advance. |
| Repeated failed reads | Check broker authentication and upstream availability. Transient failures are retried up to three times. After three failed read operations the source pauses for 60 seconds before a probe. Long Retry-After intervals are respected. |
| Partial archive sync | Inspect the latest sync status and confirm Drive has finished syncing. Retry with the original source archive. |
| SQLite error or legacy seed schema | Stop local writers. Preserve the old store and use a fresh absolute `VOL_LAB_DATA_DIR` to replay verified captures. Do not copy an active SQLite database file without its WAL. |
| Official input is stale | Check the Pages refresh step and the RBI/NSE source links. A successful endpoint response must also pass parser validation. |
| Reference checksum fails | Use the reference files and manifest from the same reviewed release. Retain existing runtime data until the reference bundle is verified. |

## Storage and recovery

Use the dated private source files and the two import receipts to verify capture coverage. The website publishes only the Research data.

New local, test, staging and production stores default to per-profile directories in the user's application state directory. An existing local installation with a recognized database or archive manifest continues using its legacy storage. Set an absolute `VOL_LAB_DATA_DIR` to choose the destination explicitly. Stop writers before switching an existing workstation. Private Drive captures remain at their original location.

The reference manifest records SHA-256 of each bundled text artifact with LF-normalized line endings. Startup checks the bundle and copies only missing files. Reference initialization preserves existing runtime files. Explicit archive replay rebuilds derived observations from their captured broker values. Update the manifest together with an intentional reference release. Daily official-input deployment writes to a separate Pages artifact.

Run `python scripts/fetch_market_data.py --status` to inspect. Run `--seed` explicitly to initialize the observation schema and replay validated complete captures in filename order. The command reports the number of archives examined, invalid archives and processed rows. Replay accepts earlier captures without a session flag only within a verified regular session and checks the underlying quote timestamp. Current web captures require the collector session flag. Summary JSON containing derived IV does not qualify as an IV archive. Sync receipts record the importer version so older imports are reprocessed in batches when provenance logic changes.

## Configuration and credentials

The supported variables and defaults are in [.env.example](../.env.example). Export variables or use `VOL_LAB_ENV_FILE`. An optional analytics token enables broker reads. On Windows, the local credential store uses DPAPI. On other systems use environment variables. `VOL_LAB_OFFLINE=true` disables direct broker and pricing refreshes. Health checks make no network requests.

## Reproducible validation

Install the recorded uv version and run `uv sync --locked --extra dev`. For a dependency update, regenerate `uv.lock`, inspect the changes and run the Python matrix, dependency audit and wheel checks. The combined branch/statement coverage floor is 50%, raised from the original 31% baseline after startup, replay and property tests were added. CI publishes coverage XML for each Python version.

Python 3.11 is the minimum supported runtime. Python 3.10 resolves to vulnerable versions of Pillow and filelock whose available fixes require a newer interpreter. The CI matrix covers Python 3.11, 3.12 and 3.13.

The five-index session audit checks both capture folders after each session. Only the coverage receipts are committed. The candle recovery workflow reads those receipts.

## NSE derivatives calendar

Pages checks both exchanges on every scheduled publication. Matching annual schedules extend the calendar used by the dashboard and forecast jobs. The last verified release survives an exchange outage. When the new annual schedule is pending, dated broker session times can establish individual trading days. An unknown future close stays unknown. Confirmed special hours survive the annual update. The health check raises an issue for a calendar check older than 36 hours, conflicting schedules, a missing annual match from 24 December, or missing Muhurat hours from 10:00 IST that day. Inspect the published `exchange-calendar.json` and the Pages calendar step. Rerun Pages after both exchanges agree. Keep the previous verified checkpoint during an outage. The collectors also read dated derivative-market hours, including announced weekend sessions. The primary collector's special-session override is `SPECIAL_SESSIONS_JSON`. [Calendar publisher](../scripts/refresh_exchange_calendar.py) · [Published calendar](https://volatilitylab.in/exchange-calendar.json)

## Collector runtime

Google allows 90 minutes of trigger runtime per user per day for consumer accounts and six hours for eligible Google Workspace accounts. The provider's quota resets 24 hours after the first request and is shared with other triggers owned by the same user. Trial Workspace accounts have additional restrictions. The collector measures its own work in a 24-hour window, so its estimate can differ from Google’s usage. [Google Apps Script quotas](https://developers.google.com/apps-script/guides/services/quotas)

The snapshot-only trigger uses the default 85-minute consumer admission threshold for the entire regular or special session. Both the active rolling window and a lower explicit operator limit survive deployment. Check `capture_profile`, `runtime_policy`, `last_snapshot_slot` and `snapshot_gap` on the status endpoint. The private Drive archive records the actual captures. A full regular session in November 2026 has 386 slots and requires average accounted runtime below 13.2 seconds per slot.

The Lab performs chart, risk and replay calculations after archive creation. Index candle publication runs in the Pages job. Legacy EOD archives remain available for historical reads. [Collector operations](../volatility_lab/cloud/apps_script/SETUP.md)

## Where the secondary captures go

Pankaj2 collects SENSEX, FINNIFTY and MIDCPNIFTY. Pankaj1 writes the compressed snapshots into the restricted secondary capture folder. File ownership determines which account uses the Drive space. Both collectors and the replay importer can read the same file. If the primary writer is unavailable, the secondary collector saves the minute locally and reports the fallback in its status response. Check `last_archive_writer` for the timestamp and owner of the latest write. Files saved during a fallback use Pankaj2's quota. Earlier archives keep their existing owners.

## Outage notifications

GitHub Actions checks the two live collectors and the published dashboard every 30 minutes. It uses dated NFO and BFO hours and gives the scheduled evening publication time to finish. An incident opens a GitHub issue assigned to the repository owner. The owner receives it through their GitHub notification settings. The half-hour primary Apps Script watchdog also checks that GitHub's scheduled health workflow has run recently. A persistent gap raises a Google trigger failure, delivered according to the primary owner's Apps Script notification settings. [Hosted health checks](https://github.com/pankagsaini/volatility-lab/actions/workflows/capture-health.yml) · [Repository issues](https://github.com/pankagsaini/volatility-lab/issues)

## Scheduled recovery and private backups

The Cloudflare Worker in `operations/worker.mjs` is configured for minutes 11, 26, 41 and 56 UTC. It has no public dispatch route. Register a private GitHub App with slug `volatility-lab-scheduler`, webhooks disabled, Actions read and write and mandatory metadata read. Install only on `pankagsaini/volatility-lab`. Set encrypted Worker bindings `VL_APP_ID` (numeric), `VL_INSTALLATION_ID` (numeric) and `VL_APP_PRIVATE_KEY` (multiline PEM). Keep the key outside the checkout and logs. The Worker signs a fresh JWT and requests a one-hour installation token scoped to this repository on each invocation. Only a workflow suspended for inactivity may be re-enabled. An operator pause stays in place.

From `operations/`, deploy using `wrangler deploy` with the checked-in configuration. Confirm the cron in Cloudflare, an invocation in its logs, then a first-attempt `Cloudflare backup` dispatch by `volatility-lab-scheduler[bot]` on master. A manual run cannot clear the backup alert. If access fails, check the installation, its repository selection and the encrypted key. To rotate, add the replacement key, verify a real scheduled dispatch and only then retire the old key. To stop fallback dispatch, suspend the Worker cron.

Both Google watchdogs report their last execution time. GitHub alerts on a missing or older-than-100-minute receipt. The secondary account checks the primary watchdog, dated capture windows, archive writes, the published calendar timestamp, automated health runs, backup dispatches and primary Drive storage. It uses public reads outside the capture lock. An unresolved fault on the next half-hour check generates a Google trigger failure, repeated at most daily per fault until recovery. Keep trigger-failure notifications enabled for both owners. Google controls delivery timing. Test with `node tests/browser/test_index_pilot.cjs` and `node tests/browser/test_collector_audit.cjs`.

For Drive, check the OAuth client actually used by the hosted jobs in Google Auth Platform. A refresh token with Drive scopes issued under external Testing can expire in seven days. After moving to Production, obtain a fresh offline grant in the primary account. Verify a successful rolling sync and a fresh Pages private backup read-back. Never paste credentials into an issue. An authorization failure can require a new grant. Primary Drive reports low space below 40 GB. Confirm Google One billing separately.

The health workflow validates both HTTPS hostnames, warns inside 14 days of certificate expiry and consults NIXI 60 days before the last verified registration expiry. Check GoDaddy auto-renewal and payment validity directly. A registry extension clears that warning. A successful HTTPS connection alone cannot confirm future billing or renewal.

The health workflow checks recent runs, captured and published sessions, missing-minute recovery receipts, the expiry feed during exchange hours, and the three daily publishing windows. Pending runs and cooldowns suppress duplicate starts. Historical backfills are outside this allowlist. The owner receives separate incidents for collector freshness and automation health. Native gaps and candles remain distinguishable.

A history-v3 receipt covers eligible, mapped requests. It cannot certify an order book or restore a missing IV. Missing bars remain unknown after a delayed second check at least 30 minutes later. Two truncated index replies defer the option sweep. An incomplete marker stops repeated dispatch for that inventory and leaves an owner finding. Review the private checkpoint for truncatedIndex, unverifiedMinutes and minutesWithoutContractMap. Preserve original files and confirmed bars. A corrected inventory reopens unresolved requests. Legacy settled archives outside the 16 and 17 December 2026 review retain their original evidence limits.

The post-close Drive check projects 245 sessions from the measured D1 export, original captures and recovery packs. It reports unavailable quota and shortfalls. D1 projections count permanent strike payload bytes only. Allow extra space for database overhead, peak sessions and other writers. These checks cannot reserve shared service capacity. Never delete archived evidence to clear an alert.

Recorded ATM uses the chain's own uniform underlying price with a lower strike on a midpoint tie and a contiguous bracket. A separately clocked cash quote can inform pricing. Compare a missing expiry with the dated Google catalogue and exchange notices before accepting a new front. Deploying Pages alone does not activate changes to the independent Workers.

Pages stores seven rotating daily checkpoint sets under `publication-checkpoints-v1` in the private staging Drive. A read-back checks the seven allowed files against the local build. The public verification artifact contains only the timestamp. A cold start tries the latest valid generation and can fall back to an earlier day. The normal Actions caches can still supply fresher copies. The live site remains available during backup failures. Investigate a missed backup after 36 hours.

### When an automation warning arrives

A green automated health run means the checks ran and both GitHub incident records were reconciled. Read the warnings and open owner issues before relying on the data. Missing reports, failed checks, failed dispatches and delivery errors keep the run red. An incomplete check preserves previous findings until a full check can confirm recovery.

The archive checks at most seven dates per collector per scheduled run. Older unverified imports, missing symbols and deferred daily closes stay visible in the automation issue. Each run can retry one earlier failed date per collector, at most once per date per IST day. Review `primary-imports.json` and `secondary-imports.json` on `backtest-session-data`. Use the archive workflow’s `day` input for immediate repair after restoring a source. A verified trading holiday or a recorded gap in the book alone does not trigger a retry.

Open [capture health](https://github.com/pankagsaini/volatility-lab/actions/workflows/capture-health.yml) and check the last successful scheduled or Cloudflare run. A manual notification test cannot prove scheduling. If the fallback is absent for four hours, check the Worker cron and binding. Run the health workflow from master with default inputs to inspect the data and catch up work. Leave the Cloudflare input unchecked. An Actions outage can prevent issue delivery. The primary Apps Script watchdog raises a trigger error after three hours without a successful automated check. Verify Google trigger failure email delivery independently.

| Warning | First action |
| --- | --- |
| A queued or running job is overdue, or retries keep failing | Open the run and check runner availability, concurrency and logs before retrying. Never launch a second writer. |
| GitHub API has 20% or less left | Inspect request volume and wait for the hourly allowance to reset before manual retries. |
| Actions cache reaches 8 GB | Verify Drive read-back before relying on a cold rebuild. Older caches can be evicted. |
| Repository or deployed site reaches 750 MB | Inspect repository and Pages sizes separately. Keep raw captures and generated research packs out of the site. |
| A recent monthly release reaches 800 assets or an asset reaches 16 MiB | Review the release before the 1,000 asset limit or the Lab reader's 20 MiB compressed limit. |
| Older candle sessions pending | Check the last full recovery log and its backlog artifact. A dated run only certifies that date. Automatic full sweeps retry between 21:00 and 07:00 IST with a two-hour cooldown. |

[GitHub Pages](https://docs.github.com/en/pages/getting-started-with-github-pages/github-pages-limits) also has a soft monthly bandwidth limit of 100 GB. The workflow cannot measure visitor bandwidth. Check for HTTP 429 responses and GitHub notices if traffic rises.

### Credential checks

The previous session's historical check starts no earlier than 07:15 IST the next day. With no optional recovery token, the monitor probes the dated NIFTY route. A successful empty response after that time raises an owner finding while the health run can still complete. This avoids triggering the Cloudflare failure retry every 15 minutes for a publication delay. Access failures and malformed responses still fail verification. A missing historical receipt is flagged from 09:15 IST. Same-day checks and collector monitoring continue on their usual schedule.

If present, the workflow checks the recovery token expiry hint and warns 35 days in advance. If a provider supplies an explicit renewal date, set `DRIVE_EXPIRES_ON` or `UPSTOX_EXPIRES_ON` to the ISO calendar date. Google can revoke offline access unexpectedly. Backup read-back and live checks detect failures when there is no published expiration. Test from the repository root with `node tests/operations/scheduler.mjs` and `python -m pytest tests/unit/test_continuity.py`.
