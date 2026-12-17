# Cloudflare dashboard cutover

17 December 2026 is the first Cloudflare-first session. Both Google collectors remain scheduled and continue writing their original Drive files. The private capture and transfer Workers keep their independent schedules. The Nubra comparison runs only in memory and never supplies missing Upstox observations.

## Reader

Only the latest complete response for each of the five index names is available. No query parameters, write operations, archive downloads, OAuth tokens or Drive bindings. The public Worker reads the existing ten D1 databases. No new market requests. The browser requires a coherent minute per group and falls back to the existing Google feed on rejection or timeout. Current market values retain their capture clocks. Secondary contract lot sizes come from the dated listing in the published snapshot or index research. The reader fails closed when that metadata is missing.

## Close and recovery

1. Check both Google collectors, the scheduled private Workers and the external monitor. Confirm D1 storage and account-wide free quotas. Public traffic shares the Worker allowance with capture. If traffic threatens the quota, disable the public reader before touching either private Worker.
2. The D1 exporter seals a Drive 1 manifest for each index after the session. Run the snapshot recovery workflow on master with a dated day input if a retry is needed. Leave the cutoff blank for a complete session. The master job reads the folder named by VL_D1_ARCHIVE_FOLDER, checks the SHA-256 of every source and writes a private verified index, desk inputs and report in the existing recovery folder.
3. A verified index references the signed-off VL1 manifest and any Google fallback originals by name and SHA-256. Retain those originals. Retrieve each selected chain and book by minute and expiry. The ivOnly flag selects the separate compact pair at its own clock. Never replace a missing side with the other source or an interpolated value.
4. Check the workflow summary for every index, missing IV, order books and fallback counts. The expiry publication follows the completed run. Run Pages again if the next scheduled release is too late. Check both latest snapshot files, published research observations and expiry series. A successful workflow alone does not imply complete data.

## Rollback

Set the GitHub Actions repository variable VL_CAPTURE_SOURCE to google, dispatch Pages, then dispatch the recovery and expiry workflows for the current session. Confirm that the published reader origin is empty and both Google feeds still refresh. Keep Cloudflare capture and transfer running. Set the variable to cloudflare and rerun recovery, expiry and Pages to restore primary selection. No deletion, key rotation or collector change is needed.
