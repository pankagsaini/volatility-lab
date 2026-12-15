# Independent minute IV archive

The private Cloudflare Worker `vl-iv-standby` samples Upstox directly from a separate clock. It runs in parallel with the two Apps Script collectors. It collects independently of the Google writers and the website. GitHub reconciles the sources after the session. There is no HTTP route for data or manual dispatch. The existing Cloudflare GitHub scheduler is a different Worker.

## What a receipt means

Each of NIFTY, BANKNIFTY, SENSEX, FINNIFTY and MIDCPNIFTY has its own private D1 database. During a dated trading window the Worker requests the nearest two active option expiries. It keeps the actual expiry-day chain until its cutoff, then advances to the next available pair. SENSEX follows BFO hours. The other four follow NFO. Cron runs every minute from 08:30 through 22:29 IST, including weekends for special sessions. The exchange schedule gates writes and the closing minute is included.

For every valid dated chain, `iv` records the request and receipt times (Unix milliseconds), broker spot, ATM strike, call and put instrument keys, both ATM IVs, and up to 20 listed strikes on either side. Each strike tuple holds strike, call IV and put IV. IV stays in Upstox percentage units. The recovered ATM IV is the arithmetic mean only if both sides are positive. There is no interpolation. A missing side stays null. The compact IV archive contains just those fields. A separate five-day buffer stores the complete option-chain responses with OI, Greeks, LTP and broker bid/ask fields. They have a receipt time. Only the Google feeds carry separate timestamped quote checks and matched futures.

## Automatic recovery

The private Worker binds five additional databases named vl-eod-<symbol>, initialized with `buffer.sql`. Keep the original five IV databases and apply `schema.sql` there only. The temporary databases use a rolling 120-hour window with bounded cleanup. Each listed expiry through the third monthly contract has one compressed chain per minute, capped at nine dates for NIFTY and SENSEX and three for the other indices. Near expiries have priority. Never add a second timer for the same Worker.

`snapshot-recovery.yml` runs at 16:17 and 22:37 IST. Only master can use the encrypted Actions secrets VL_D1_READ_TOKEN (account D1 Read only) and VL_D1_ACCOUNT_ID. Renew these independently from the Upstox Analytics token. The job reads exchange timings and both verified Google inventories, checks the observed minute of each chain and fetches only the missing records. It preserves valid Google observations. An IV supplement for a zero pair must match the existing ATM strike and both instrument IDs.

Each run saves privately under `upstox-eod-recovery` using the existing Drive archive writer. A dated gzipped report names each applicable content-addressed index file. Compressed files have a verified Drive checksum and SHA-256 readback. Read records by symbol, minute, expiry, then strike and side. Respect the original request and receipt timestamps. A chain is separate from an IV-only observation. Neither can establish a timestamped fill. These packs stay out of the original folders, public replays and execution checks.

For a delayed run use Actions → Reconcile five-index EOD snapshots → Run workflow on master. Leave the inputs empty to run after the close. A date and optional inclusive HH:MM minute allow a private partial recovery without changing the current daily alert. Review the saved report, residual IV gaps and chain gaps separately. Recheck gaps within five days while complete chain copies are available. An unresolved outage, unreadable inventory, or 70% D1 storage threshold raises a dedicated owner incident. The summary contains counts and times only.

A primary and backup reading in the same minute can be several seconds apart. Keep both original timestamps. Never substitute a different expiry or strike, use an IV receipt as proof of a fill, or call the secondary observation a Google capture.

## Read back an outage

Use Node 22.13 or newer and Wrangler authenticated to the Lab account with D1 access. From the repository root, choose a new private output path outside the checkout. On Windows set `WRANGLER_JS` to the absolute path to Wrangler's `bin/wrangler.js` when only the command shim is available.

```sh
node operations/iv-backup/recover.mjs 2026-12-15 11:30 11:34 /private/path/minutes.json
```

The interval includes both end minutes in IST. Request only the affected exchange hours. Exit 0 means each requested minute has two usable dated ATM pairs for each index. Exit 2 saves the available rows and lists incomplete minutes separately for each index. A failed database read or a contract identity mismatch stops export. Existing output files cannot be overwritten. Keep all exports private.

1. Compare the capture files, broker dates and per-index missing minutes in the primary archive.
2. Export the same interval from D1. Confirm the actual receipt time, expiry, numerical strike, underlying and side. Keep backup records separately identified. A missing timer cannot be reconstructed from a later LTP.
3. Check the `incidents` table for broker, timer or validation errors. A missing invocation can produce no row at all. Compare observed minutes with the expected calendar, and inspect the Worker's scheduled events for exceptions or CPU limits.
4. After recovery, confirm consecutive receipts on both systems. Do not stop either live collector to test the backup.

## Operate and renew

Run `node tests/operations/iv-backup.mjs` before deploying. The offline test blocks every external source except simulated Upstox, uses the production SQL schema and reads back the private recovery format. It also covers partial broker failure, zero IV, duplicate delivery, stale minutes, ATM gaps, exchange breaks and the expiry cutoff.

The ten bindings and their database names are in `wrangler.toml`. Retain the existing databases when updating code. For a fresh account, create the named databases and apply `schema.sql` to each before enabling the schedule. Verify the deployed bindings, disabled public and preview URLs, and the cron. Set only the market-data Analytics credential in the Worker secret `UPSTOX_ANALYTICS` using the Cloudflare dashboard or the hidden Wrangler secret prompt. Never put a token in a file, command argument, log, source or CI variable. The backup needs renewal separately when you rotate the token in Apps Script.

Permanent IV receipts and Drive recovery files have no automatic deletion. Check database sizes and export verified private copies before approaching the account limits. A missing front IV or failed request or write fails the event. A stored back-month chain with unavailable IV still leaves a dated incident and an incomplete minute in the recovery export. Google health checks do not certify this backup. The same broker, exchange timetable and validity of the Analytics credential remain shared dependencies.
