# Research performance and replay checks

The changes on `codex/research-performance` were tested locally on 12 December 2026 against master `df15afe`. Measurements are elapsed times on one Windows machine. Compare outputs before comparing speed. Timings include different workloads and must be read separately.

| Workload | Reference | Revised | What matched |
|---|---:|---:|---|
| Implied volatility from futures-backed EOD chains | 118.0 ms | 4.3 ms | Same 1,396 finite solutions among 3,588 input slots. Maximum difference 0.00000042 percentage points. |
| Five-index paired exit study | 77.17 s | 32.69 s first run, 2.86 s repeat | Both JSON outputs byte-for-byte, including 8,259 session and cycle rows, exclusions, dated costs and slippage. |
| Five-index Dhan wing study at two fixed strike steps | Prior saved results | 41.36 s first run, 6.46 s repeat | 5,979 session rows byte-for-byte and identical parsed summary. These timings exclude the separate Upstox 20-delta book study. |
| Chart capture selection on a mounted local archive | 312 reads | 312 first run, 6 repeat | Same marks, surfaces and close observations for 38 dates. The latest date was read again. |
| Rolling reader in Node, 89 fixed-pair sessions | 1.54 s | 1.24 s | All 89 results, including missing-data statuses. |

The chart comparison used 10,868 snapshot filenames with stand-in identity metadata from local file stats. Production requires Drive IDs, sizes and checksums. Local measurements exclude live Drive round trips, the rest of the Pages build and live Apps Script runtime. Measure those separately after deployment.

## Repeat the checks

Use the project environment from the repository root. Set `PACKS` to a private local copy of the verified replay catalog and ZIPs, `SCORED` to the dated scored-session CSV, and `WORK` to a new private output directory outside the repository. The commands below use PowerShell.

```powershell
python -m scripts.research.benchmark_iv
python -m scripts.research.paired_exits "$env:PACKS" "$env:SCORED" "$env:WORK/base"
python -m scripts.research.paired_exits "$env:PACKS" "$env:SCORED" "$env:WORK/first" --workers 4 --cache "$env:WORK/cache"
python -m scripts.research.paired_exits "$env:PACKS" "$env:SCORED" "$env:WORK/repeat" --cache "$env:WORK/cache"
Get-FileHash "$env:WORK/*/early-exit*.json"
python -m scripts.research.wing_divergence --packs "$env:PACKS" --sessions "$env:WORK/base/wings.csv"
python -m scripts.research.wing_divergence --packs "$env:PACKS" --sessions "$env:WORK/first/wings.csv" --workers 4 --cache "$env:WORK/cache"
python -m scripts.research.wing_divergence --packs "$env:PACKS" --sessions "$env:WORK/repeat/wings.csv" --cache "$env:WORK/cache"
Get-FileHash "$env:WORK/*/wings.csv"
python -m pytest -q tests/unit/test_batch_iv.py tests/unit/test_research_packs.py tests/unit/test_surface_publication.py tests/unit/test_paired_exits.py tests/unit/test_wing_divergence.py
node tests/browser/test_rolling_replay.cjs
```

For a given output name the three hashes should agree. The original serial path remains the default. Each run checks every selected pack against its catalog SHA-256 before reading cached rows. The cache binds a study to its source code, pack name and digest, and strike step. It contains private derived observations. Keep it outside Drive and public artifacts. Omit `--cache` to force a fresh decode. Fees, eligibility, summaries and training splits are calculated after the cache lookup.

The IV benchmark runs five passes on the checked-in EOD chains and compares the median times. Small arrays, custom tolerances and custom bounds use the scalar solver. The batch solver also delegates fragile near-boundary quotes to that solver. Greeks already use array operations.

## Publication and recovery

The Pages job already saves the checksummed history checkpoint. Its new daily summaries include no raw chains or Drive IDs. A changed inventory, processing rules or calendar invalidates reuse. Unknown checksums, future availability and the latest completed session require a fresh read. Candle-dependent calculations and calibration precedence are rebuilt. A missing checkpoint triggers a cold build when the archive is healthy. The existing dated fallback for an outage remains in place.

Check the `Reused X of Y daily capture summaries` log on the second successful build and compare the latest observation timestamps against the source. Keep the existing checkpoint available during outages. To force a cold rebuild, use a new empty checkpoint directory with the normal authenticated publisher.

The Apps Script reader is a separate deployment. Verify a fixed-strike straddle and strangle with filters on and off against one archive generation. The reader rejects automatic hedge adjustments. A revised close, source receipt, calendar, pack or calculation version requires a new run. Check that a request pinned to the old generation fails and the CSV identifies the generation used.

## C++ decision

A separate C++ WebAssembly experiment matched all five exit outputs on each of 5,982 entered fixed-strike paths, including incomplete paths. Another 2,167 recorded sessions lacked a valid entry or signal and 110 had no option day. Both remained excluded. The median of 11 scans of preloaded paths was 14.1 ms in WebAssembly and 15.1 ms in equivalent JavaScript. That test excludes extraction, decoding and charges. It does not measure a native Python extension. Windows Application Control blocked the locally compiled DLL. The Python suite ran with a temporary pure-Python Hypothesis 6.135.26 because the installed native Hypothesis module was also blocked. The project lockfile is unchanged. No native component is required by the Lab.

Revisit compiled code for repeated strategy sweeps only if profiling shows that calculation time dominates full research runs. Preserve strike selection, next-minute execution, missing evidence, costs and net P&L in any comparison.
