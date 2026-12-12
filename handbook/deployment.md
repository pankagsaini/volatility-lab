# Configuration and deployment

## Local research

Install the package and run `python -m volatility_lab --health`. For a Python-based website preview, first run `node scripts/stage_backtest.cjs`, then `python -m http.server 8000 --directory docs`. Tested Python versions are 3.11, 3.12 and 3.13.

Broker tokens are optional for saved research. Direct collection requires an Upstox analytics token through the supported environment variable or encrypted local store. Export settings in the process environment or point `VOL_LAB_ENV_FILE` at a local file with `KEY=value` lines. Exported values take precedence. Never put credentials in public HTML, URL query strings, committed settings or logs.

## Website

For the optional local HTTP API, install `python -m pip install ".[web]"` and run `python -m volatility_lab.web_server`. The checkout serves the desk from `docs/`. The installed wheel exposes API documentation at `http://127.0.0.1:8000/docs`.

Pages uses **GitHub Actions**, not legacy branch deployment. `.github/workflows/pages.yml` runs the browser tests, fetches RBI/NSE inputs into the deployment artifact, uploads `docs/` and deploys with scoped Pages/OIDC permissions.

It runs on master pushes, manual dispatch and daily at 03:00, 12:00 and 15:00 UTC (08:30, 17:30 and 20:30 IST). These are scheduled starts. The publication run records the actual deployment time. Source failure retains dated committed inputs. The browser withholds model calculations after seven days without a verified rate check or after a factsheet ages beyond 62 days. Broker observations remain separate.

The Pages custom domain is `volatilitylab.in`, recorded in `docs/CNAME`. In GitHub Pages settings select **GitHub Actions** as the source and enable **Enforce HTTPS**. Manage DNS at the authoritative DNS provider for the domain registered with GoDaddy. The Pages origin for `www` is `pankagsaini.github.io`.

GitHub Pages serves the public dashboard directly on the custom domain. The deployment checks the homepage, logo, crawl files and dashboard data with anonymous requests.

The public repository contains the committed replay files, research CSVs and dashboard snapshot.

Merge through protected PR checks. Verify deployed HTML, published pricing-input dates and browser status. Roll back by reverting through a checked PR.

## Apps Script

Follow [cloud setup](../volatility_lab/cloud/apps_script/SETUP.md). Tokens and trigger authorization are managed inside Apps Script; a website deployment does not update Apps Script.

After a collector release, record the active script version, trigger owner, recent execution times and remaining runtime quota. Check front-chain quote coverage at 09:20, 09:25 and 15:15 IST and reconcile partial captures against their catalogue dates.

ContentService responses use application status fields; an authorization failure is not necessarily HTTP 401. Public reads must remain separate from privileged collection/configuration actions.

### Rolling Backtest reader

The rolling Backtest has a dedicated versioned web-app deployment in Pankaj1’s already-authorized Apps Script project. The private Drive catalogue retains schema 1. The public reader uses schema 2. A catalogue response includes the calculation version, a frozen session calendar, a SHA-256 generation and verified windows. The generation covers the entire private catalogue, effective calendar and calculation version. The website never receives Drive credentials, raw closes or raw packs.

Pin every replay request to the generation from `action=catalog` along with its window, revision and strategy. Check the same generation and calculation version in every reply. A mismatch invalidates the run. Bump `RollingReplay.version` when changing execution, filter or aggregate logic. Coordinate the reader and Pages release because an old client or gateway cannot verify the new protocol. For a rollback, restore the matching pair of versions.

For a reader release, include `volatility_lab/cloud/rolling_backtest/Gateway.gs`, `docs/scripts/rolling-replay.js` and `docs/scripts/trading-sessions.js` in the version snapshot. Route its `doGet(e)` exclusively to the gateway. When updating this deployment in the shared project, save the exact current editor source before staging the version and restore that source after versioning. Verify that the normal collector deployment still points at its original version. A reader change and a Pages release are independent. Test `action=catalog` and real `action=replay` outputs for all five symbols. The endpoint URL is in `docs/scripts/rolling-workspace.js`.

The **Sync rolling Backtest from first Drive** workflow reads the same Pankaj1 staging folder and credentials as the Dhan downloader. Packs live in the private `verified-rolling-replay-v1` subfolder. Per-window catalogue publication occurs after the uploaded pack checksum has been verified. A failed or interrupted sync resumes from the catalogue on the next run. Trigger the workflow manually to reconcile immediately.

### Fixed-clock option history

The Volatility tab shows the spot-nearest front ATM mark at 15:15 IST, NIFTY weekly and BANKNIFTY monthly. Each dot represents a recorded session. The comparison table reports the underlying broker counts per metric and lookback. Empty statistics indicate unavailable input or fewer than the required observations. The original last-capture chart retains its separate sampling rule.

To enable historical Dhan comparisons, configure `VOLAB_BROKER_HISTORY_DB` and `VOLAB_IV_CALIBRATION` on the machine holding the frozen annual broker databases and reviewed calibration. Run `python scripts/publish_chart_history.py --export-seed PATH` with a private output path. Upload this aggregate JSON to private Drive where the Pages reader has access. Set repository Actions variables `UNIFIED_IV_SEED_FILE_ID` to the file ID and `UNIFIED_IV_SEED_SHA256` to the printed digest. Changes to the frozen aggregate require a new digest. With both variables unset, Pages builds the 15:15 history from archived Upstox captures alone.

Each build reads the pinned aggregate, scans accepted captures and recomputes the statistics. A usable Upstox row takes precedence for its date, including any missing wings. Public history contains dated ATM observations, source metadata and aggregate statistics. The private DuckDB files, raw responses, calibrations and Drive credentials stay outside the Pages artifact. Eligible dated front-expiry forecasts can include their preceding observed ATM reference. Forecast training continues to use completed spot candles.

## Expiry-day remaining volatility

The 0DTE card shows the square root of forecast remaining one-minute index return variance, in percent of spot. Forecasts run from 09:45 to 15:29 IST on regular 09:15–15:30 expiry sessions and reach zero at close. NIFTY and SENSEX use the average remaining variance from the same minute on up to 52 prior complete expiries. BANKNIFTY, FINNIFTY and MIDCPNIFTY use expiry-adjusted EGARCH fitted on 252 complete sessions. The selection uses the five-index walk-forward study's full-period QLIKE. In its 2026 subset, the historical profile also led on BANKNIFTY and MIDCPNIFTY.

The EGARCH calculation reads completed Upstox cash-index candles, including the opening bar, directly from the public intraday endpoint. If a required candle is unavailable the card waits and retries. Calibration dates appear on the card. Calibration is a versioned release step. To refit, run `python scripts/fit_remaining_volatility.py PATH_TO_VERIFIED_RESEARCH_ARRAYS --through YYYY-MM-DD` and review the resulting `docs/expiry-volatility-models.json`. The input files are the private walk-forward study's per-index NPZ arrays of ordered session dates, complete 375-minute basis-point returns and verified expiry flags. Only model parameters and aggregate minute profiles are published.
