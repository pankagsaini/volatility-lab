# Configuration and deployment

## Local research

Install the package and run `python -m volatility_lab --health`. Preview the static website with `python -m http.server 8000 --directory docs`. Tested Python versions are 3.11, 3.12 and 3.13.

Broker tokens are optional for saved research. Direct collection requires an Upstox analytics token through the supported environment variable or encrypted local store. Export settings in the process environment or point `VOL_LAB_ENV_FILE` at a local file with `KEY=value` lines. Exported values take precedence. Never put credentials in public HTML, URL query strings, committed settings or logs.

## Website

For the optional local HTTP API, install `python -m pip install ".[web]"` and run `python -m volatility_lab.web_server`. The checkout serves the desk from `docs/`. The installed wheel exposes API documentation at `http://127.0.0.1:8000/docs`.

Pages uses **GitHub Actions**, not legacy branch deployment. `.github/workflows/pages.yml` runs the browser tests, fetches RBI/NSE inputs into the deployment artifact, uploads `docs/` and deploys with scoped Pages/OIDC permissions.

It runs on master pushes, manual dispatch and daily at 03:00, 12:00 and 15:00 UTC (08:30, 17:30 and 20:30 IST). These are scheduled starts. The publication run records the actual deployment time. Source failure retains dated committed inputs. The browser withholds model calculations after seven days without a verified rate check or after a factsheet ages beyond 62 days. Broker observations remain separate.

The Pages custom domain is `volatilitylab.in`, recorded in `docs/CNAME`. In GitHub Pages settings select **GitHub Actions** as the source and enable **Enforce HTTPS**. Manage DNS at the authoritative DNS provider for the domain registered with GoDaddy. The Pages origin for `www` is `pankagsaini.github.io`. Preserve the Cloudflare proxy and Worker route when changing DNS.

Pages publishes the dashboard assets. Cloudflare deploys the invite and landing-page logic separately. For an edge release, record the Worker version and custom-domain route in the operator's deployment record, then open the homepage in a signed-out browser and compare it with the intended landing page. Verify the invited desk in a separate signed-in session.

The public repository contains the committed replay files, research CSVs, dashboard snapshot and the prospective paper feed. Website sign-in applies to the branded site. The current paper publishing job requires a public repository. A change in dataset visibility also requires a publishing plan for that job.

Merge through protected PR checks. Verify deployed HTML, published pricing-input dates and browser status. Roll back by reverting through a checked PR.

## Apps Script

Follow [cloud setup](../volatility_lab/cloud/apps_script/SETUP.md). Tokens and trigger authorization are managed inside Apps Script; a website deployment does not update Apps Script.

After a collector release, record the active script version, trigger owner, recent execution times and remaining runtime quota. Check front-chain quote coverage at 09:20, 09:25 and 15:15 IST and reconcile partial captures against their catalogue dates.

ContentService responses use application status fields; an authorization failure is not necessarily HTTP 401. Public reads must remain separate from privileged collection/configuration actions.

### Fixed-clock option history

The Volatility tab shows the spot-nearest front ATM mark at 15:15 IST, NIFTY weekly and BANKNIFTY monthly. Each dot represents a recorded session. The comparison table reports the underlying broker counts per metric and lookback. Empty statistics indicate unavailable input or fewer than the required observations. The original last-capture chart retains its separate sampling rule.

To enable historical Dhan comparisons, configure `VOLAB_BROKER_HISTORY_DB` and `VOLAB_IV_CALIBRATION` on the machine holding the frozen annual broker databases and reviewed calibration. Run `python scripts/publish_chart_history.py --export-seed PATH` with a private output path. Upload this aggregate JSON to private Drive where the Pages reader has access. Set repository Actions variables `UNIFIED_IV_SEED_FILE_ID` to the file ID and `UNIFIED_IV_SEED_SHA256` to the printed digest. Changes to the frozen aggregate require a new digest. With both variables unset, Pages builds the 15:15 history from archived Upstox captures alone.

Each build reads the pinned aggregate, scans accepted captures and recomputes the statistics. A usable Upstox row takes precedence for its date, including any missing wings. Public history contains dated ATM observations, source metadata and aggregate statistics. The private DuckDB files, raw responses, calibrations and Drive credentials stay outside the Pages artifact. Eligible dated front-expiry forecasts can include their preceding observed ATM reference. Forecast training continues to use completed spot candles.
