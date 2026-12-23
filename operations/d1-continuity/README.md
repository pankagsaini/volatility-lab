# Private D1 archive and monitor

The existing `vl-iv-standby` Worker reads Upstox directly. The two Google collectors continue on their own clocks. Keep them running. This second Worker, `vl-d1-continuity`, reads the ten existing D1 databases and sends private, verified copies to the primary Drive. It has no public route, Upstox token, object-storage binding or dependency on a running PC. Its deployment does not replace the capture Worker.

## What is recorded

- A session uses the dated NFO or BFO clock in D1. A normal 09:15â€“15:45 data window contains 391 slots including the final minute. The 0DTE test ends before 15:30 and covers 375 minutes. Never join the two counts.
- Once a block is two minutes old, the Worker copies its IV rows, original compressed chains, option books and reference quotes to Drive. New blocks contain at most two slots. The first deployment also wrote four-slot blocks. The reader accepts either size. Each VL1 file starts with a newline-terminated JSON header, followed by the original gzip members at the recorded offsets.
- Names include SHA-256. The receipt must match the size, checksum, account ownership and private sharing state. Only then can the D1 cursor advance. After the last block the Worker checks coverage in order and writes a separate manifest for each index. The manifest records the scheduled minutes so a missing block fails verification.
- A sealed manifest means the export is complete. Check `stats.missing` for gaps. Each entry contains IST HHMM and three flags for missing front IV, missing listed chains and missing book groups. `front` counts valid paired front ATM IV. `full` also requires every expected chain and book group. A present book can have stale quotes or insufficient size. Check its original timestamps, expected, received, fresh and usable counts before pricing or replay.
- Drive recovery packs and the public chart still use the existing identity-checked EOD workflow. An archived minute can be ineligible for publication. Never fill an IV by interpolation or pair strikes across different expiries.
- Nubra is a comparison only. Every five minutes during regular trading the monitor checks the same minute, dated expiry and ATM strike, fresh call and put, and contemporaneous spot. It reports mismatches above two volatility points or 0.3% spot difference. No Nubra quotes or credentials are saved by this Worker.

## Monitoring and recovery

1. Healthchecks normally receives a heartbeat each minute. Its email channel goes to the primary owner. A failure sends status labels only. A missing heartbeat can also mean a disabled cron or a Worker error. Check the Cloudflare scheduled invocations and the latest `continuity/status` row in the NIFTY IV database. Timestamps are Unix milliseconds. Older diagnostic rows can outlive a recovery.
   During an active session, an isolated Drive data response of 429, 500, 502, 503 or 504 can wait for the next scheduled export. The previous minute must be healthy, both exchanges must have another minute and no other incident can be pending. The failed status includes `retryAt`. No success or failure ping is sent for that minute. The failed block stays at its original cursor. A repeat failure goes to Healthchecks immediately. Missing heartbeat supervision stays active. Authentication, access, evidence, unknown errors and overnight backlog warnings do not get this allowance.
2. During the session the minute check looks back two minutes, warns on two consecutive missing front pairs or chain/book groups and flags databases at 350 MB. Every three minutes check both collector timestamps, triggers, primary archive writer and website availability. The five-minute Nubra probe can fail if the publisher, feed or matching contract is unavailable. Keep matched broker records separate.
3. The usual 19:30 IST check reads the deployed snapshot and forecast dates. The 22:30 check adds the five exchange closing chains. Late sessions get at least three hours after close. A failed publication check retries every 15 minutes overnight. Check the exchange file, Pages logs and dated data before rerunning publication. Never relabel yesterday's close.
4. In each IV database inspect the export state and individual receipts. If a permission or capacity error stopped progress, correct the cause and leave the cursor in place. After hours the Worker checks the last five calendar dates plus today. It attempts one eligible date per tick in rotation, up to four two-minute parts per index. It reserves a slot every 15 minutes overnight for publication checks. Quiet inventories cache for up to 15 minutes. Restore access promptly. Raw staging expires after five calendar days, even during an outage. Do not delete the original Google files.
5. If a quote is missing, run **Reconcile five-index EOD snapshots** on master for the affected session while the staging data is available. Review the residuals and rerun expiry publication if needed. GitHub still publishes the public site. The private export and outage notifications work independently.

```sql
SELECT id, data FROM daily WHERE id IN ('continuity/status', 'continuity/last-reason',
  'continuity/latest-error', 'd1-export/v1/YYYY-MM-DD', 'publication/YYYY-MM-DD');
SELECT id, json_extract(data,'$.stats.missing') FROM daily
 WHERE id LIKE 'd1-export/v1/YYYY-MM-DD/%' AND json_array_length(data,'$.stats.missing') > 0;
```

Download a manifest and its referenced VL1 files into the same private folder. Run the offline verifier on the unmodified manifest name.

```sh
python scripts/verify_d1_archive.py /private/path/YYYY-MM-DD-SYMBOL-manifest-SHA256.json
node tests/operations/iv-backup.mjs
node tests/operations/d1-continuity.mjs
python -m pytest -q tests/unit/test_verify_d1_archive.py
```

## Deployment boundaries

Use the existing Workers Free account and bindings in `wrangler.toml`. Deploy only this directory. Keep both `workers_dev` and preview URLs disabled. Workers secrets are `HEARTBEAT` (the private Healthchecks ping URL) and `DRIVE` (JSON with folder, client_id, client_secret and refresh_token). Never paste these values into GitHub or logs. The Drive application must have the restricted `drive.file` grant on the primary account. The unshared, owned destination must carry the application property `lab=vl-d1-v1`. An external Google app in Testing can lose its refresh grant in seven days. Resolve the app status and renew consent if necessary before relying on unattended operation.

Track CPU and daily limits across the account. Review the [Workers limits](https://developers.cloudflare.com/workers/platform/limits/), [D1 limits](https://developers.cloudflare.com/d1/platform/limits/) and [D1 usage](https://developers.cloudflare.com/d1/platform/pricing/). The ten existing databases fill the free database count. Stay below 500 MB per database, five million rows read and 100,000 written daily. Do not enable billing or discard archival evidence to clear an alert.

### Session checks

The private minute job uses the same dated segment hours as capture. A partial schedule is recorded separately, retried and never promoted to a complete calendar. A single absent minute now fails inspection after the two-minute arrival allowance. See each index's `continuity/latest-warning` for exact missing timestamps. This warning does not authorize synthetic fills.

* The primary database records `opening/YYYY-MM-DD`. The two minutes before open test for an offline publisher. Only fresh, advancing spot and paired ATM IV after the open count as a successful stream. Failures retry at five-minute intervals. Compare the first successful time with the Nubra Cloud run log to distinguish an automatic launch from manual recovery. A connection alone cannot prove API key renewal.
* `desk/YYYY-MM-DD` flags a secondary runtime within five minutes of the reported rolling limit. Check trigger history and archive freshness before restarting. Never add a second trigger.
* `close-check/YYYY-MM-DD` compares saved Nubra ATM pairs with the non-expired Upstox list, recording counts and absent expiries only. An omission is a coverage warning, not proof of a broker fault. Verify the exchange listing and source health before using that term. Review remaining-volatility calibration after 90 days. A review warning does not replace or refit the model.
* Healthchecks receives status only. For an outage inspect `continuity/status`, the Nubra run log, both collector schedules and D1 receipts. Keep running sources in place. Check recovery with actual later timestamps and verified archive receipts.

### Backlog and recovery boundaries

Check `continuity/backlog` in the NIFTY database. An unsealed prior session stays visible. When its earliest raw minute reaches 120 hours the monitor flags an expired archive and leaves the original data untouched. An expired window cannot be verified by this automatic retry. Resolve the underlying evidence gap separately. The history scan uses saved full and partial hours, so a session missing both clocks needs independent calendar reconciliation. It does not certify continued availability of earlier Drive files.

A lease is acquired before a block or manifest write. SQLite compares the lease again inside the same transaction as each receipt and cursor update. A delayed worker can no longer overwrite a newer receipt. Two timed-out requests can still leave unused content-addressed objects on Drive, which must remain subject to receipt reconciliation.

The offline regression runs as part of `node tests/operations/d1-continuity.mjs` with Node 22.15+ or Node 24. Run it without any broker or provider credentials. It uses temporary in-memory SQLite and a synthetic Drive service. Before any provider release, check actual CPU, D1 and task budgets separately and preserve a verified rollback.

## Optional stream diagnostics

The combined capture and Drive heartbeat treats known Nubra startup, publisher, comparison and close labels as advisory while unattended broker renewal is on hold. They remain visible under advisory in continuity/status. A healthy heartbeat only confirms the essential monitored paths. Capture, Google, archive, website reachability, publication, model and unknown errors still fail the check. This preserves the primary DOWN transition during an optional stream outage. No additional alert endpoint or credentials are used.
