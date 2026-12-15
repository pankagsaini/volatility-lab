# One-minute index capture pilot

Deploy `Code.gs`, `SnapshotMetrics.gs`, `PrimaryArchive.gs`, and `appsscript.json` from this folder as a standalone Apps Script project on the capture account. Set `CAPTURE_FOLDER_ID` to a private folder owned by that account (or supply `DEPLOYED_CAPTURE_FOLDER` in an untracked project file). Save the Upstox Analytics token as the private script property `UPSTOX_TOKEN`.

For a folder shared with a single named collaborator, set `DEPLOYED_ARCHIVE_COLLABORATOR` to their email in the private deployment file. The collaborator may have Editor or Viewer access. The trigger account must own the folder and general access must be Restricted.

Run `armPilot` as the project owner. It checks the broker's option-chain access for all three indices, finds the next shared BFO and NFO session and installs five one-time triggers, one minute apart. Re-running during the scheduled pilot returns its original start. The owner can inspect broker errors in the execution log. A delayed trigger records its actual start time and skips a missed minute.

SENSEX includes listed weeklies and monthlies through the third listed monthly expiry. FINNIFTY and MIDCPNIFTY use the listed monthlies. Each capture includes broker option chains, timestamped spot and available same-expiry futures quotes, and timestamped option books at the nearest strike. A complete capture writes a private gzip file before publishing its timestamp.

The recurring collector reserves each minute before contacting the broker or writing to Drive. A stalled request cannot reserve the next minute. Once Drive confirms the file, the collector updates the latest snapshot and each available index. An older upload that finishes late can fill its own expiry IV minute or 15:15 mark without moving a newer quote backwards. A missing trigger or missing broker response can still leave a gap. Check the dated Drive files against the expected minutes before attributing a gap to an overlap warning.

The read-only web app serves the latest capture. For selected legs, the archive preserves the original chain under `chain_market_data`. A full quote can replace the displayed chain price only when the same instrument supplies a positive price and a trade time within 120 seconds of capture, at or before the quote timestamp. The replay exporter applies this rule to older captures too. When a price changes, `chainLtp` records the original call and put prices by strike. A chain price without trade evidence remains an undated mark.

When a cash index stops updating, the archive keeps fresh option books in `option_only`. The last traded price is available only when the broker also supplies a fresh trade timestamp. A valid book can therefore have an empty traded price.

The minute worker checks its schedule daily. A separate 30-minute watchdog restores a missing worker while the schedule is enabled. `?action=status` shows both triggers, archive-folder readiness, the latest successful capture by data type, and the time and category of the most recent failure. Compare the failure and success timestamps when checking recovery. Research-mark pointers cover 90 calendar days. The original compressed Drive snapshots retain their own history.

The Lab enables the three index selectors after validating the first complete pilot response. Its dated closing-risk series comes from the existing historical Drive. Regenerate that series with `python scripts/publish_index_pilot_history.py <index-expansion-folder>` from the repository root.
