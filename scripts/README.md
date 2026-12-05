# Commands and workflows

Run commands from the repository root. The GitHub Actions workflows record the arguments, dependency versions and credential names used by the hosted jobs.

| Task | Entry points |
| --- | --- |
| Refresh forecasts, closing chains and index research | [Pages workflow](../.github/workflows/pages.yml) · [Forecast refresh](refresh_forecasts.py) · [Exchange closing chains](publish_eod_chains.py) · [Secondary index research](publish_index_research.py) |
| Import a trading session | [Archive workflow](../.github/workflows/session-archive.yml) · [Scheduled importer](update_session_archive.py) · [Session validation and merge](import_replay_sessions.py) |
| Build or verify public replays | [Replay export](build_replay_data.py) · [Site staging](stage_backtest.cjs) · [Published file verification](verify_session_archive.py) |
| Reproduce a volatility forecast | [Index reliability checks](audit_index_reliability.py) |
| Maintain private broker history | [Broker-history commands, SQL and dependencies](broker_history/) · [Guide](../handbook/broker-history.md) |
| Recover Dhan option candles | [Backfill workflow](../.github/workflows/dhan-options-backfill.yml) · [Downloader](dhan_options_downloader.py) · [Operator guide](../handbook/dhan-backfill.md) |
| Reproduce historical strategy studies | [Research commands](research/) · [Protocols and results](../handbook/reviews/README.md) |

Find browser and standalone-command regressions in the [test directory](../tests/README.md).
