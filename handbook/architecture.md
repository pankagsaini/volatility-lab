# Architecture

The public static website and Python research/collection package are independent. Apps Script collects and archives Upstox snapshots. The dashboard displays market research and historical replays.

| Package | Owns |
| --- | --- |
| core | Calendar, quote/candle validation and history conventions |
| pricing | Black-76/BSM mathematics, model selection, official inputs and surfaces |
| forecasting | Volatility forecasts, term structure and regimes |
| backtest | Strategy simulation, fees, point-in-time signals and historical replay |
| ingestion | Broker/cloud adapters, downloads, pacing and archive synchronization |
| storage | Atomic persistence, archive coverage and input provenance |
| services | Application-facing market/expiry/futures data and refresh coordination |
| research | Experiments, model validation and relative-value research |
| ui | Model comparison helpers, download controls and optional local HTTP adapter |
| runtime | Startup, settings and operational diagnostics |

Root modules are **compatibility aliases only**. Add implementation to its owning package. `__init__`, `_compat` and `__main__` contain only package/CLI infrastructure. An AST-based test enforces this boundary.

Old imports (`import option_math`, `volatility_lab.option_math`) and canonical imports (`volatility_lab.pricing.option_math`) resolve to the same module object, preserving caches, monkeypatches and public APIs. New code should use canonical imports. Subpackages load lazily.


Python package tests live under unit, integration and smoke. Standalone command fixtures live in [tests/cli](../tests/cli/) and browser and collector checks in [tests/browser](../tests/browser/). Node regressions execute shipped browser/Apps Script functions against fixtures. Tests must not require production credentials, place trades or overwrite live archives. Calculation changes need numerical/behavioral assertions.
