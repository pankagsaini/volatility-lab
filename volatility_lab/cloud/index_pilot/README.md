# One-minute index capture pilot

Deploy `Code.gs`, `SnapshotMetrics.gs`, and `appsscript.json` from this folder as a standalone Apps Script project on the capture account. Set `CAPTURE_FOLDER_ID` to a private folder owned by that account (or supply `DEPLOYED_CAPTURE_FOLDER` in an untracked project file). Save the Upstox Analytics token as the private script property `UPSTOX_TOKEN`.

Run `armPilot` as the project owner. It checks the broker's option-chain access for all three indices, finds the next shared BFO and NFO session and installs five one-time triggers, one minute apart. Re-running during the scheduled pilot returns its original start. The owner can inspect broker errors in the execution log. A delayed trigger records its actual start time and skips a missed minute.

SENSEX includes listed weeklies and monthlies through the third listed monthly expiry. FINNIFTY and MIDCPNIFTY use the listed monthlies. Each capture includes broker option chains, timestamped spot and available same-expiry futures quotes, and timestamped option books at the nearest strike. A complete capture writes a private gzip file before publishing its timestamp.

The read-only web app serves the latest capture. `?action=status` returns the scheduled slots, the preflight strike counts and each recorded attempt's outcome and elapsed milliseconds. Compare scheduled slots with successful observations to measure delivery and runtime.

The Lab enables the three index selectors after validating the first complete pilot response. Its dated closing-risk series comes from the existing historical Drive. Regenerate that series with `python scripts/publish_index_pilot_history.py <index-expansion-folder>` from the repository root.
