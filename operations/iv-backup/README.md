# Independent minute IV archive

The private Cloudflare Worker `vl-iv-standby` samples Upstox directly from a separate clock. It runs in parallel with the two Apps Script collectors. It never waits for a Google failure, reads a Google snapshot, writes to Drive or changes the website. There is no HTTP route for data or manual dispatch. The existing Cloudflare GitHub scheduler is a different Worker.

## What a receipt means

Each of NIFTY, BANKNIFTY, SENSEX, FINNIFTY and MIDCPNIFTY has its own private D1 database. During a dated trading window the Worker requests the nearest two active option expiries. It keeps the actual expiry-day chain until its cutoff, then advances to the next available pair. SENSEX follows BFO hours. The other four follow NFO. Cron runs every minute from 08:30 through 22:29 IST, including weekends for special sessions. The exchange schedule gates writes and the closing minute is included.

For every valid dated chain, `iv` records the request and receipt times (Unix milliseconds), broker spot, ATM strike, call and put instrument keys, both ATM IVs, and up to 20 listed strikes on either side. Each strike tuple holds strike, call IV and put IV. IV stays in Upstox percentage units. The recovered ATM IV is the arithmetic mean only if both sides are positive. There is no interpolation. A missing side stays null. The backup does not include order books, trade prices, Greeks, futures or every far expiry. Use the main archives for those.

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

The five bindings and their database names are in `wrangler.toml`. Retain the existing databases when updating code. For a fresh account, create the named databases and apply `schema.sql` to each before enabling the schedule. Verify the deployed bindings, disabled public and preview URLs, and the cron. Set only the market-data Analytics credential in the Worker secret `UPSTOX_ANALYTICS` using the Cloudflare dashboard or the hidden Wrangler secret prompt. Never put a token in a file, command argument, log, source or CI variable. The backup needs renewal separately when you rotate the token in Apps Script.

There is no automatic deletion. Check database sizes and export verified private copies before approaching the account limits. A missing front IV or failed request or write fails the event. A stored back-month chain with unavailable IV still leaves a dated incident and an incomplete minute in the recovery export. Google health checks do not certify this backup. The same broker, exchange timetable and validity of the Analytics credential remain shared dependencies.
