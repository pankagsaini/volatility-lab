# Cloudflare dashboard cutover

17 December 2026 is the first Cloudflare-first session. Both Google collectors remain scheduled and continue writing their original Drive files. The private capture and transfer Workers keep their independent schedules. The Nubra comparison runs only in memory and never supplies missing Upstox observations.

## Reader

The site and the Pages build fetch five static JSON files under `/v1/` on `vl-desk-static`. The destination must have only assets, no user script, no Worker-first routing, no preview URLs and no service or database bindings. Visitor requests cannot execute the reader or query D1. The internal `vl-desk-reader` is reachable only by service binding. Disable workers.dev, preview URLs, custom domains and routes on both the reader and publisher.

The scheduled `vl-desk-publisher` uses the read-only service interface to request the existing five projections. It waits until 44 seconds after the minute to allow receipt processing. It sends a complete set of original bytes with matching slots in one asset manifest. It does not contact the broker or write D1. An error leaves the previous release in place. The browser still checks capture clocks and group coherence before use, falls back to the separate Google source on failure and rejects incomplete secondary contract metadata. Preserve the original day and time on every retry.

Use the separate `publisher.toml` for this cron. Set ACCOUNT to the account identifier through the deployment environment. Bind STATIC_EDITOR as a secret with Individual Workers Editor on **vl-desk-static only**. Never grant access to other Workers, D1, DNS or account administration. Bootstrap the static destination with a harmless status asset before granting that role. An optional one-time SEED_MINUTE is a UTC epoch minute in milliseconds for staging a recent completed close only. Omit it in normal operation.

Watch publisher exceptions and confirmed file age independently of a healthy capture. Verify an asset-only release through requests for a known symbol and an unknown path. Confirm all five hashes match a same-minute read, including a wide-book minute, before retiring a reader URL. Recheck freshness after making it private.

## Close and recovery

1. Check both Google collectors, the scheduled private Workers and the external monitor. Confirm D1 storage and account-wide free quotas. Confirm the old public reader is disabled. If the publisher misbehaves, pause only its trigger and keep both source paths and the monitor running.
2. The D1 exporter seals a Drive 1 manifest for each index after the session. Run the snapshot recovery workflow on master with a dated day input if a retry is needed. Leave the cutoff blank for a complete session. The master job reads the folder named by VL_D1_ARCHIVE_FOLDER, checks the SHA-256 of every source and writes a private verified index, desk inputs and report in the existing recovery folder.
3. A verified index references the signed-off VL1 manifest and any Google fallback originals by name and SHA-256. Retain those originals. Retrieve each selected chain and book by minute and expiry. The ivOnly flag selects the separate compact pair at its own clock. Never replace a missing side with the other source or an interpolated value.
4. Check the workflow summary for every index, missing IV, order books and fallback counts. After reconciliation, check both latest snapshot files and the published research observations against the dated closing marks. Use **Publish website and daily forecasts** if the next scheduled release is too late. A successful workflow alone does not imply complete data.

## Rollback

For a static publication regression, roll the publisher back to the last verified version. If a full switch back is required, first verify the retained reader service and current quota. Re-enable its workers.dev URL with previews disabled, check all five responses, then revert the website origin, browser policy and build allowlist together. Retire the publisher schedule only after the fallback is confirmed. This reversal restores exposure to the shared quota. Avoid it during heavy public traffic.

Set the GitHub Actions repository variable VL_CAPTURE_SOURCE to google, run **Reconcile five-index EOD snapshots** for the affected session and then **Publish website and daily forecasts**. Confirm that the published reader origin is empty and both Google feeds still refresh. Keep Cloudflare capture and transfer running. Set the variable to cloudflare and rerun recovery followed by Pages to restore primary selection. No deletion, key rotation or collector change is needed.
