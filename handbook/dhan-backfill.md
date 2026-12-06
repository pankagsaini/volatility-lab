# Dhan historical options backfill

Use **Actions → Dhan Historical Options Backfill → Run workflow** on `master`. The primary seed runs on manual dispatch. The optional **check_access_only** reads the existing archive, lock document and Dhan profile.

## Range and progress

The frozen plan covers 27 November 2021 through 26 November 2026 inclusive, by 30-calendar-day windows. It contains 61 windows per index. NIFTY uses weekly and monthly rolling option series, BANKNIFTY monthly. The selectors, strikes, fields and date boundaries are the same as the v4 archive. Underlying index ZIPs and historical IV samples are separate datasets. A rolling ATM-relative series can change strikes during a session.

In **Dhan minute history staging**, the `history-v1_2021-11-27_2026-11-27` folder contains window ZIPs, coverage CSVs and partial work. Keep the `.in-progress` directories, pending queue, quota ledger, backups and writer document. The offline summary records each ZIP's SHA-256 and residual gaps. The hosted writer records revisions it changes in `options-integrity.json`.

A validated option reply with zero in-window candles settles that exact strike, expiry, side and date range during collection. The worker retains the raw reply and reports the missing spot dates and minutes. A partially populated range is still checked for missing trading dates. A malformed reply or failed request leaves the range unresolved. Restarts reuse the same evidence, including older partial-window and daily checkpoints.

## Five-year secondary-index download

The **secondary_five_year** input runs the SENSEX, MIDCPNIFTY and FINNIFTY seed. The repository variable **DHAN_SECONDARY_FIVE_YEAR** schedules a resume at two minutes past each hour IST on the default branch. Scheduled workers download for up to 58 minutes. After a timed stop saves its Drive checkpoints, the workflow queues a successor immediately if one is needed. GitHub runner availability and checkpoint transfer time determine the actual restart time. The primary seed has its own freeze switch. Both downloads share the same eight-worker options downloader, Drive writer lock and quota ledger. The shared pacer spaces requests at least 220 milliseconds apart (about 4.55 starts per second across all workers) and backs off when Dhan requests a retry. A single background uploader verifies receipt and series checkpoints before ZIP publication or handoff. The ledger reserves up to 500 requests in advance and carries usage across runs under the published limit of 100,000 Data API requests per day. [Dhan rate limits](https://github.com/dhan-oss/dhanhq-skills/blob/main/skills/dhanhq/references/error-codes.md#rate-limits)

The request covers 5 December 2021 through 4 December 2026 inclusive. The worker saves one-minute index CSV ZIPs under **index-candles-1m** and records the underlying coverage in **spot-coverage.json**. The options pass checks the latest session for all three indices, then continues from the oldest dates. It requests rolling calls and puts, including OHLC, volume, open interest, strike, underlying and broker IV. Each cycle requests ATM ±10 for the front expiry and ATM ±3 for the next two. SENSEX requests monthly and weekly expiries. FINNIFTY and MIDCPNIFTY request monthly expiries across the whole period. Existing verified archives retain previously downloaded weeklies. For windows ending before the 15 May 2023 SENSEX derivatives relaunch (exclusive end on or before 15 May), four validated empty front-expiry ATM calls and puts produce a `before_relaunch` receipt. This records the probe scope. Any in-window candle triggers the full grid. Spot CSV coverage is independent. The relaunch is documented in BSE notices 20230327-65 and 20230427-25.

A MIDCPNIFTY window wholly before the 24 January 2022 options launch is recorded as **before_listing** in the options report. The independent spot download still requests those dates. [NSE annual report, page 118](https://nsearchives.nseindia.com/s3fs-public/inline-files/NSE%20Annual%20Report%202022%20%281%29.pdf#page=120)

The private folder **Dhan minute history staging / secondary-five-year_2021-12-05_2026-12-04** lives on Pankaj1’s Drive. Each options ZIP contains the broker responses and member SHA-256 hashes. **progress.json** records the Drive checksum and actual spot and option row counts per window. **coverage.csv** identifies missing minutes and selectors. A successful archive write can include broker-confirmed empty series. These rolling series provide candle prices for historical research.

## Offline audit and targeted repair

Run from the repository root against the private archive. The following PowerShell commands use the Drive for desktop mount.

```powershell
$stage = 'G:/My Drive/Historical Data/Volatility Lab - Historical Archives/Dhan minute history staging'
$archive = Join-Path $stage 'history-v1_2021-11-27_2026-11-27'
$plan = Join-Path $stage 'targeted-repair-plan.json'
python scripts/dhan_options_downloader.py --offline-audit "$archive" --output "$plan" --workers 4
python scripts/dhan_options_downloader.py --repair-plan "$plan" --dry-run
```

Stage 1 reads every planned ZIP and writes a private plan plus `offline-integrity-summary.json` beside it. It checks manifest membership, SHA-256, request identity, candle arrays and dated receipts. It compares actual IST minute timestamps and applies the original endpoint's date boundaries. A minute present in spot and absent from every option series is a `structural_provider_gap`. Other sparse missing minutes and candles with unusable IV are `illiquid_or_invalid_iv`. The invalid-IV count flags local pricing review. A usable price, strike, expiry and pricing inputs are still required for any local estimate.

A `recoverable_targeted_gap` requires two traded sibling strikes within two strike steps in the same cycle, ordinal and side. Ordinarily the affected selector must have traded at least half the spot minutes with option observations on the same or an adjacent archived trading date. A whole-day outage at front ATM or ATM±1 can also qualify from the sibling evidence alone. A partial-day block requires at least 15 consecutive corroborated minutes. Damaged members are listed separately for dated reconstruction. The summary marks shared-clock counts as provisional wherever a member is unreadable. An unreadable ZIP directory or untrusted manifest requires a verified backup. Re-audit after applying a repair.

After Drive syncs the plan, run a hosted dry run to verify the current private revisions and receipts. Apply the same plan with the existing single writer. The printed count covers distinct uncached daily requests. Transport retries can consume additional broker quota.

```powershell
$sha = (Get-FileHash -LiteralPath $plan -Algorithm SHA256).Hash.ToLowerInvariant()
gh workflow run dhan-options-backfill.yml -R pankagsaini/volatility-lab --ref master -f repair_plan_sha256=$sha -f dry_run=true
gh workflow run dhan-options-backfill.yml -R pankagsaini/volatility-lab --ref master -f repair_plan_sha256=$sha -f dry_run=false
```

## Google and Dhan authorization

1. Use the Google account that owns the staging folder. Enable the Drive and Docs APIs for your own Google OAuth client. The existing hosted worker uses the Drive scope `https://www.googleapis.com/auth/drive` to manage pre-existing personal Drive files and their lock document. This grants broad Drive access. Use it only with an OAuth client you control.
2. For a web client using Google's OAuth Playground, register `https://developers.google.com/oauthplayground` as the exact redirect URI. In Playground settings select **Use your own OAuth credentials** and **Offline** access. Authorize the Drive scope and exchange the authorization code for a refresh token. An external OAuth app in Testing can issue short-lived refresh grants. Check the project's publishing status and Google's verification requirements for your use case.
3. Save the matching `DHAN_DRIVE_CLIENT_ID`, `DHAN_DRIVE_CLIENT_SECRET` and `DHAN_DRIVE_REFRESH_TOKEN` in the repository's Actions secrets. Keep `DHAN_ACCESS_TOKEN` current and ensure the Dhan Data API subscription is active. Enter values only in their secret fields.
4. Run the access check. A Google `invalid_grant` requires a fresh grant. A Dhan profile failure requires checking the Dhan token or plan. A passed check with an occupied lock verifies credentials but does not start a second downloader.

[Google OAuth Playground](https://developers.google.com/oauthplayground/) · [Google offline access](https://developers.google.com/identity/protocols/oauth2/web-server#offline) · [OAuth token expiration](https://developers.google.com/identity/protocols/oauth2#expiration) · [Dhan authentication](https://dhanhq.co/docs/v2/authentication/)

## Retiring the data subscription

After reviewing every archived revision and recording residual gaps, set the Actions repository variable `DHAN_SEED_FROZEN` to `true`. This skips the manual downloader job, including entitlement checks. A worker already running completes its own checkpoint before retirement. The frozen archive, calibration tools and forward Upstox publishers only need read access to their inputs. The token can be removed once the active worker has finished.

## Colab handover

The hosted workflow continues across runner time limits. The **Dhan Options Backfill** notebook is the interactive alternative and uses the same worker, staging and lock. In Colab, save `DHAN_ACCESS_TOKEN` in Secrets, grant the notebook access and run all cells. Select the staging-folder owner for Google authorization. Colab may end a session at any time. Reopen the notebook to resume, or let GitHub continue once its credentials are working. [Colab runtime limits](https://research.google.com/colaboratory/faq.html#idle-timeouts)

To transfer from an old notebook, interrupt its running cell and let its cleanup finish when possible. Check **Runtime → Manage sessions** and disconnect the old Dhan runtime before taking over. If the old Colab lock survives, run the hosted access check. Its output includes a handoff value specific to that lock. With the old runtime confirmed disconnected, dispatch the download with that value in **stopped_colab**. A changed lock invalidates the handoff. The hosted worker can automatically reclaim locks from completed GitHub attempts. A timestamp alone cannot release a Colab writer.
