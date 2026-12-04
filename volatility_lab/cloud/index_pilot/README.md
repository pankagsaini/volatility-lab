# One-minute index capture pilot

Deploy `Code.gs`, `SnapshotMetrics.gs`, and `appsscript.json` from this folder as a standalone Apps Script project on the capture account. Set `CAPTURE_FOLDER_ID` to a private folder owned by that account (or supply `DEPLOYED_CAPTURE_FOLDER` in an untracked project file). Save the Upstox Analytics token as the private script property `UPSTOX_TOKEN`.

For a folder shared with a single named collaborator, set `DEPLOYED_ARCHIVE_COLLABORATOR` to their email in the private deployment file. The collaborator may have Editor or Viewer access. The trigger account must own the folder and general access must be Restricted.

Run `armPilot` as the project owner. It checks the broker's option-chain access for all three indices, finds the next shared BFO and NFO session and installs five one-time triggers, one minute apart. Re-running during the scheduled pilot returns its original start. The owner can inspect broker errors in the execution log. A delayed trigger records its actual start time and skips a missed minute.

SENSEX includes listed weeklies and monthlies through the third listed monthly expiry. FINNIFTY and MIDCPNIFTY use the listed monthlies. Each capture includes broker option chains, timestamped spot and available same-expiry futures quotes, and timestamped option books at the nearest strike. A complete capture writes a private gzip file before publishing its timestamp.

The read-only web app serves the latest capture. When a cash index stops updating, the archive can still retain fresh, timestamped option quotes in `option_only`. Those quotes support marking existing contracts without a spot or an ATM strike. `?action=status` reports the folder check, last archive time, captured symbols (for newly written files), scheduled slots, preflight strike counts and pilot attempts.

The Lab enables the three index selectors after validating the first complete pilot response. Its dated closing-risk series comes from the existing historical Drive. Regenerate that series with `python scripts/publish_index_pilot_history.py <index-expansion-folder>` from the repository root.
