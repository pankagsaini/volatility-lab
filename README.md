# Volatility Lab

[![CI](https://github.com/pankagsaini/volatility-lab/actions/workflows/ci.yml/badge.svg)](https://github.com/pankagsaini/volatility-lab/actions/workflows/ci.yml)

Volatility Lab is an Indian index-options research desk. It shows option chains, implied and historical volatility, expiry forecasts and custom backtests for NIFTY, BANKNIFTY, SENSEX, FINNIFTY and MIDCPNIFTY.

[Open the desk](https://volatilitylab.in/) · [Build a backtest](https://volatilitylab.in/#backtest) · [Find recorded data](archive/README.md)

## Find your way around

| If you want to… | Start here |
| --- | --- |
| Understand a price, forecast or simulated trade | [Data sources and trust](handbook/data-and-trust.md) · [Backtest rules](handbook/custom-backtests.md) |
| Find a session, its expiry coverage or its import receipt | [Data catalog](archive/README.md) |
| Change the website or a model | [Website source](docs/) · [Python package](volatility_lab/) · [Architecture](handbook/architecture.md) |
| Maintain the two collectors | [NIFTY and BANKNIFTY](volatility_lab/cloud/apps_script/SETUP.md) · [SENSEX, FINNIFTY and MIDCPNIFTY](volatility_lab/cloud/index_pilot/README.md) |
| Run a data job or diagnose a missed close | [Publishing and archive commands](scripts/README.md) · [Operator runbook](handbook/operations.md) |
| Review a past audit or reproduce a study | [Historical reviews](handbook/reviews/README.md) · [Research evidence](archive/research/) |

The default branch, `master`, supplies the application and the baseline replay archive. The scheduled importer writes new verified sessions to `backtest-session-data`. GitHub Pages combines both when publishing the desk. [Session archive branch](https://github.com/pankagsaini/volatility-lab/tree/backtest-session-data) · [Archive runs](https://github.com/pankagsaini/volatility-lab/actions/workflows/session-archive.yml)

## Run locally

With Node.js and npm installed, preview the website from the repository root.

```sh
npm ci --ignore-scripts
npm run dev
```

For Python development, use Python 3.11–3.13. The following commands install the locked environment and run its health check.

```sh
python -m pip install uv==0.13.8
uv sync --locked --extra dev --extra web
uv run python -m volatility_lab --health
```

The health check reports missing or stale local research inputs. The operator runbook covers initializing a workstation and selecting an existing archive. Keep broker credentials in the configured private store. [Deployment guide](handbook/deployment.md) · [Operator runbook](handbook/operations.md)

## Verify a change

```sh
uv run --locked --extra dev --extra web python -m pytest
node tests/browser/test_frontend.cjs
node tests/browser/test_pricing_policy.cjs
```

CI also checks archive staging, collector behavior, the browser interface and an installed Python wheel. Standalone broker commands have their own offline fixtures. [Test suites](tests/README.md) · [Documentation index](handbook/README.md)
