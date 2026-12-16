# Test suites

Run these commands from the repository root.

| Suite | Location | Run |
| --- | --- | --- |
| Core calculations, integrations and startup | [Unit](unit/), [integration](integration/), [smoke](smoke/) | `uv run --locked --extra dev --extra web python -m pytest` |
| Browser calculations, archive fixtures and collector fixtures | [Browser and Apps Script](browser/) | `node tests/browser/test_frontend.cjs` runs the research and replay checks. See [CI](../.github/workflows/ci.yml) for the collector, pricing and browser commands. |
| Standalone broker commands | [CLI fixtures](cli/) | `python -m unittest discover -s tests/cli -t tests` |

The full CLI suite uses the [broker-history dependencies](../scripts/broker_history/requirements.txt). CI runs the Dhan fixtures separately from the DuckDB and Parquet fixtures so each job installs its required packages. The dashboard integration test runs against a local copy of the published desk.
