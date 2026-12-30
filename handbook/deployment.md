# Configuration and deployment

## Local research

Install the package and run `python -m volatility_lab --health`. For a Python-based website preview, run `python -m http.server 8000 --directory docs`. Tested Python versions are 3.11, 3.12 and 3.13.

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

### Fixed-clock option history

The Volatility tab shows the spot-nearest front ATM mark at 15:15 IST, NIFTY weekly and BANKNIFTY monthly. Each dot represents a recorded session. The comparison table reports the underlying broker counts per metric and lookback. Empty statistics indicate unavailable input or fewer than the required observations. The original last-capture chart retains its separate sampling rule.

To enable historical Dhan comparisons, configure `VOLAB_BROKER_HISTORY_DB` and `VOLAB_IV_CALIBRATION` on the machine holding the frozen annual broker databases and reviewed calibration. Run `python scripts/publish_chart_history.py --export-seed PATH` with a private output path. Upload this aggregate JSON to private Drive where the Pages reader has access. Set repository Actions variables `UNIFIED_IV_SEED_FILE_ID` to the file ID and `UNIFIED_IV_SEED_SHA256` to the printed digest. Changes to the frozen aggregate require a new digest. With both variables unset, Pages builds the 15:15 history from archived Upstox captures alone.

Each build reads the pinned aggregate, scans accepted captures and recomputes the statistics. A usable Upstox row takes precedence for its date, including any missing wings. Public history contains dated ATM observations, source metadata and aggregate statistics. The private DuckDB files, raw responses, calibrations and Drive credentials stay outside the Pages artifact. Eligible dated front-expiry forecasts can include their preceding observed ATM reference. Forecast training continues to use completed spot candles.

## Expiry-day remaining volatility

The 0DTE card shows the square root of forecast remaining one-minute index return variance, in percent of spot. Forecasts run from 09:45 to 15:29 IST on regular 09:15–15:30 expiry sessions and reach zero at close. NIFTY and SENSEX use the average remaining variance from the same minute on up to 52 prior complete expiries. BANKNIFTY, FINNIFTY and MIDCPNIFTY use expiry-adjusted EGARCH fitted on 252 complete sessions. The selection uses the five-index walk-forward study's full-period QLIKE. In its 2026 subset, the historical profile also led on BANKNIFTY and MIDCPNIFTY.

The EGARCH calculation reads completed Upstox cash-index candles, including the opening bar, directly from the public intraday endpoint. If a required candle is unavailable the card waits and retries. Calibration dates appear on the card. Calibration is a versioned release step. To refit, run `python scripts/fit_remaining_volatility.py PATH_TO_VERIFIED_RESEARCH_ARRAYS --through YYYY-MM-DD` and review the resulting `docs/expiry-volatility-models.json`. The input files are the private walk-forward study's per-index NPZ arrays of ordered session dates, complete 375-minute basis-point returns and verified expiry flags. Only model parameters and aggregate minute profiles are published.

The expiry buyer uses the same release for historical spot movement. At each regular minute it compares the next 5, 15 or 30 minutes across up to 52 complete expiry sessions from December 2024 onward. The signed endpoint percentiles and median upward and downward excursions use one-minute closes, including the opening reference at minute zero. Puts reverse the direction and percentile order. These are spot statistics scaled to the current level. They are separate from the forward break-even and from a trade backtest.

Track contract pins one observed ask in the open tab. The chart records subsequent verified bids for that contract only. Switching away or reloading can leave gaps or end the observation. The one-lot cost input excludes the spread. Black-76 scenarios anchor price changes to the current bid and stop before settlement averaging. Final settlement requires a verified exchange value. No last print substitutes for it.
