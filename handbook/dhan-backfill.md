# Dhan historical options backfill

Use **Actions → Dhan Historical Options Backfill → Run workflow** on `master`. The scheduled worker resumes hourly from the same private Google Drive archive. Run **check_access_only** first after a credential change. That check reads the existing archive, lock document and Dhan profile without placing orders, requesting historical candles or writing checkpoints.

## Range and progress

The frozen plan covers 27 November 2021 through 26 November 2026 inclusive, by 30-calendar-day windows. It contains 61 windows per index. NIFTY uses weekly and monthly rolling option series, BANKNIFTY monthly. The selectors, strikes, fields and date boundaries are the same as the v4 archive. Underlying index ZIPs and historical IV samples are separate datasets. A rolling ATM-relative series can change strikes during a session.

In **Dhan minute history staging**, the `history-v1_2021-11-27_2026-11-27` folder contains the final window ZIPs, coverage CSVs and partial work. Keep the `.in-progress` directories, pending queue, quota ledger, backups and writer document. A ZIP count measures packaging progress. Completion requires matching all 122 revisions against `options-integrity.json`; consult the remaining minute and IV gaps even after the status becomes `archived_pending_review`.

Validated one-day broker replies with empty candle arrays count as evidence of a gap. The raw reply and missing-day counts are retained. A malformed reply, request failure or unverified date stays unresolved. The worker charges every retry against its rate budget and resumes from checksummed checkpoints.

## Google and Dhan authorization

1. Use the Google account that owns the staging folder. Enable the Drive and Docs APIs for your own Google OAuth client. The existing hosted worker uses the Drive scope `https://www.googleapis.com/auth/drive` to manage pre-existing personal Drive files and their lock document. This grants broad Drive access. Use it only with an OAuth client you control.
2. For a web client using Google's OAuth Playground, register `https://developers.google.com/oauthplayground` as the exact redirect URI. In Playground settings select **Use your own OAuth credentials** and **Offline** access. Authorize the Drive scope and exchange the authorization code for a refresh token. An external OAuth app in Testing can issue short-lived refresh grants. Check the project's publishing status and Google's verification requirements for your use case.
3. Save the matching `DHAN_DRIVE_CLIENT_ID`, `DHAN_DRIVE_CLIENT_SECRET` and `DHAN_DRIVE_REFRESH_TOKEN` in the repository's Actions secrets. Keep `DHAN_ACCESS_TOKEN` current and ensure the Dhan Data API subscription is active. Enter values only in their secret fields.
4. Run the access check. A Google `invalid_grant` requires a fresh grant. A Dhan profile failure requires checking the Dhan token or plan. A passed check with an occupied lock verifies credentials but does not start a second downloader.

[Google OAuth Playground](https://developers.google.com/oauthplayground/) · [Google offline access](https://developers.google.com/identity/protocols/oauth2/web-server#offline) · [OAuth token expiration](https://developers.google.com/identity/protocols/oauth2#expiration) · [Dhan authentication](https://dhanhq.co/docs/v2/authentication/)

## Retiring the data subscription

After reviewing every archived revision and recording residual gaps, set the Actions repository variable `DHAN_SEED_FROZEN` to `true`. This skips the downloader job for scheduled, push and manual triggers, including entitlement checks. A worker already running completes its own checkpoint before retirement. The normal completed-archive check also returns before opening a Dhan session when all Drive signatures match. The frozen archive, calibration tools and forward Upstox publishers only need read access to their inputs. The token can be removed once the active worker has finished.

## Colab handover

The hosted workflow continues across runner time limits. The **Dhan Options Backfill** notebook is the interactive alternative and uses the same worker, staging and lock. In Colab, save `DHAN_ACCESS_TOKEN` in Secrets, grant the notebook access and run all cells. Select the staging-folder owner for Google authorization. Colab may end a session at any time. Reopen the notebook to resume, or let GitHub continue once its credentials are working. [Colab runtime limits](https://research.google.com/colaboratory/faq.html#idle-timeouts)

To transfer from an old notebook, interrupt its running cell and let its cleanup finish when possible. Check **Runtime → Manage sessions** and disconnect the old Dhan runtime before taking over. If the old Colab lock survives, run the hosted access check. Its output includes a handoff value specific to that lock. With the old runtime confirmed disconnected, dispatch the download with that value in **stopped_colab**. A changed lock invalidates the handoff. The hosted worker can automatically reclaim locks from completed GitHub attempts. A timestamp alone cannot release a Colab writer.
