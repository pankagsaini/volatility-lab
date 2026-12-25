# Private D1 archive and monitor

The existing `vl-iv-standby` Worker reads Upstox directly. The two Google collectors continue on their own clocks. Keep them running. This second Worker, `vl-d1-continuity`, reads the ten existing D1 databases and sends private, verified copies to the primary Drive. It has no public route, Upstox token, object-storage binding or dependency on a running PC. Its deployment does not replace the capture Worker.

## What is recorded

- A session uses the dated NFO or BFO clock in D1. A normal 09:15â€“15:45 data window contains 391 slots including the final minute. The 0DTE test ends before 15:30 and covers 375 minutes. Never join the two counts.
- Once a block is two minutes old, the Worker copies its IV rows, original compressed chains, option books and reference quotes to Drive. New blocks contain at most two slots. The first deployment also wrote four-slot blocks. The reader accepts either size. Each VL1 file starts with a newline-terminated JSON header, followed by the original gzip members at the recorded offsets.
- Names include SHA-256. The receipt must match the size, checksum, account ownership and private sharing state. Only then can the D1 cursor advance. After the last block the Worker checks coverage in order and writes a separate manifest for each index. The manifest records the scheduled minutes so a missing block fails verification.
- A sealed manifest means the export is complete. Check `stats.missing` for gaps. Each entry contains IST HHMM and three flags for missing front IV, missing listed chains and missing book groups. `front` counts valid paired front ATM IV. `full` also requires every expected chain and book group. A present book can have stale quotes or insufficient size. Check its original timestamps, expected, received, fresh and usable counts before pricing or replay.
- Drive recovery packs and the public chart still use the existing identity-checked EOD workflow. An archived minute can be ineligible for publication. Never fill an IV by interpolation or pair strikes across different expiries.
- The main site uses Upstox. The retired secondary desk has no scheduled website, quote, stream or closing checks. Its old diagnostic records remain available for review.

## Monitoring and recovery

1. Healthchecks normally receives a heartbeat each minute. Its email channel goes to the primary owner. A failure sends status labels only. A missing heartbeat can also mean a disabled cron or a Worker error. Check the Cloudflare scheduled invocations and the latest `continuity/status` row in the NIFTY IV database. Timestamps are Unix milliseconds. Older diagnostic rows can outlive a recovery.
   During an active session, an isolated Drive data response of 429, 500, 502, 503 or 504 can wait for the next scheduled export. The previous minute must be healthy, both exchanges must have another minute and no other incident can be pending. The failed status includes `retryAt`. No success or failure ping is sent for that minute. The failed block stays at its original cursor. A repeat failure goes to Healthchecks immediately. Missing heartbeat supervision stays active. Authentication, access, evidence, unknown errors and overnight backlog warnings do not get this allowance.
   The private `continuity/latest-error` row includes a `causes` entry per failed index. Match its timestamp to the incident. `selection` covers initial cursor or clock checks, `source` covers reading and assembling a block, and `index_or_rpc` covers unclassified index or task failures. For Drive data calls, `http_*` records a verified response class, `response` flags unreadable JSON, `listing` flags incomplete results, and `receipt` flags a failed file check. `drive_unconfirmed` means upload processing failed without a confirmed category. Do not infer a service outage from it. Shared authorization errors still use `continuity/last-reason`. These categories never grant a retry.
2. During the session the minute check looks back two minutes and warns on a missing front pair, chain or book group. It flags databases at 350 MB. Both Google collectors and the main website are checked every three minutes.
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

## Private retention readback

The separate `ArchiveReadback` service entrypoint accepts a current overnight visit with an exact sealed manifest and up to three named parts. It uses only the existing restricted Drive grant, streams and verifies the requested bytes, and returns the request identity and hashes. It cannot upload, change an export cursor or disclose credentials or file contents. It has no public URL or independent schedule. See the [retention procedure](../eod-retention/README.md) for the failure behavior, budgets and rollout order.

## Deployment boundaries

Use the existing Workers Free account and bindings in `wrangler.toml`. Deploy only this directory. Keep both `workers_dev` and preview URLs disabled. Workers secrets are `HEARTBEAT` (the private Healthchecks ping URL) and `DRIVE` (JSON with folder, client_id, client_secret and refresh_token). Never paste these values into GitHub or logs. The Drive application must have the restricted `drive.file` grant on the primary account. The unshared, owned destination must carry the application property `lab=vl-d1-v1`. An external Google app in Testing can lose its refresh grant in seven days. Resolve the app status and renew consent if necessary before relying on unattended operation.

Track CPU and daily limits across the account. Review the [Workers limits](https://developers.cloudflare.com/workers/platform/limits/), [D1 limits](https://developers.cloudflare.com/d1/platform/limits/) and [D1 usage](https://developers.cloudflare.com/d1/platform/pricing/). The ten existing databases fill the free database count. Stay below 500 MB per database, five million rows read and 100,000 written daily. Do not enable billing or discard archival evidence to clear an alert.

### Session checks

The private minute job uses the same dated segment hours as capture. A partial schedule is recorded separately, retried and never promoted to a complete calendar. A single absent minute now fails inspection after the two-minute arrival allowance. See each index's `continuity/latest-warning` for exact missing timestamps. This warning does not authorize synthetic fills.

* The monitor reads the dated catalogue and archive cursor together during inspection. The writer still reads the cursor independently and verifies its lease. A failed grouped clock read alerts and retries the individual clock lookup.
* `desk/YYYY-MM-DD` flags a secondary runtime within five minutes of the reported rolling limit. Check trigger history and archive freshness before restarting. Never add a second trigger.
* `model-check/YYYY-MM-DD` records the remaining-volatility model check separately from historical broker close comparisons. Failed model checks retry after 30 minutes. Review calibration after 90 days.
* Healthchecks receives status only. For an outage check the latest continuity status, both collector schedules, the main website and the D1 receipts. Confirm recovery with actual timestamps and matching hashes.

### Backlog and recovery boundaries

Check `continuity/backlog` in the NIFTY database. An unsealed prior session stays visible. When its earliest raw minute reaches 120 hours the monitor flags an expired archive and leaves the original data untouched. An expired window cannot be verified by this automatic retry. Resolve the underlying evidence gap separately. The history scan uses saved full and partial hours, so a session missing both clocks needs independent calendar reconciliation. It does not certify continued availability of earlier Drive files.

A lease is acquired before a block or manifest write. SQLite compares the lease again inside the same transaction as each receipt and cursor update. A delayed worker can no longer overwrite a newer receipt. Two timed-out requests can still leave unused content-addressed objects on Drive, which must remain subject to receipt reconciliation.

The offline regression runs as part of `node tests/operations/d1-continuity.mjs` with Node 22.15+ or Node 24. Run it without any broker or provider credentials. It uses temporary in-memory SQLite and a synthetic Drive service. Before any provider release, check actual CPU, D1 and task budgets separately and preserve a verified rollback.

## Scheduled workload

Quiet inventory checks keep a maximum interval of 15 minutes. A sweep on a quarter hour schedules its next check one minute early to avoid colliding with publication checks. Unresolved sessions bypass this cache. Model and publication checks keep their original deadlines. The offline outage suite verifies all five manifests, the 980 blocks, the publication deadlines, the Google checks and the failed-read fallback.
